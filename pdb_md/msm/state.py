"""Run-state ledger, hashing helpers, and the run lock for ``pdb-md msm``.

``state.json`` lives at the run root.  It records the selected engine and its
version under ``tools``, the configuration hash, and one :class:`StageRecord`
per stage (status, input hash, relative artifact paths, timestamps, last
error).  A stage may be skipped only when it is ``done``, its input hash still
matches, and every recorded artifact still exists.

The hashing helpers intentionally mirror :mod:`pdb_md.md.state` but are
implemented independently: the two pipelines are allowed to evolve their
ledgers separately.  ``hash_or_missing`` never raises for an absent file so a
first ``--dry-run`` can plan before any upstream artifact exists.
"""

import fcntl
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .errors import ConfigError, PreflightError

#: Chunk size used by ``file_fingerprint`` for the head/tail samples.
_FINGERPRINT_CHUNK = 64 * 1024
#: Files at or below this size are hashed whole rather than by head/tail.
_FINGERPRINT_WHOLE = 4 * 1024


def _utc_now() -> str:
    """Return the current UTC time in ISO 8601 form."""

    return datetime.now(timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    """Return the hex sha256 digest of ``text`` encoded as UTF-8."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the hex sha256 digest of ``path`` without loading it whole."""

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_parts(parts: Sequence[object]) -> str:
    """Hash a sequence of config fragments / hashes as one stable value.

    The parts are serialised with ``json.dumps(..., sort_keys=True,
    default=str)``, so nested mappings are key-sorted recursively while unknown
    leaf objects become their ``str()``.  Sequence order is preserved and
    matters: callers pass parts in a fixed, documented order.
    """

    payload = json.dumps(list(parts), sort_keys=True, default=str)
    return sha256_text(payload)


def file_fingerprint(path: Path) -> str:
    """Return a cheap change-detector fingerprint for a potentially huge file.

    Full sha256 is unacceptable for trajectories that can reach tens of GB.
    Instead hash the size, ``st_mtime_ns``, and the first and last 64 KiB of
    content.  Files of at most 4 KiB are read whole.  Any change in size,
    mtime, or sampled content changes the fingerprint.

    Note this is a change detector, not a cryptographic integrity check.
    """

    path = Path(path)
    stat = path.stat()
    digest = hashlib.sha256()
    digest.update("{}:{}".format(stat.st_size, stat.st_mtime_ns).encode("ascii"))

    with open(path, "rb") as handle:
        if stat.st_size <= _FINGERPRINT_WHOLE:
            digest.update(handle.read())
        else:
            digest.update(handle.read(_FINGERPRINT_CHUNK))
            if stat.st_size > _FINGERPRINT_CHUNK:
                handle.seek(-_FINGERPRINT_CHUNK, os.SEEK_END)
                digest.update(handle.read(_FINGERPRINT_CHUNK))
    return digest.hexdigest()


def _relative_posix(path: Path, root: Path) -> str:
    """Express ``path`` relative to ``root`` using posix separators."""

    path = Path(path)
    root = Path(root)
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        pass
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def hash_or_missing(
    path: Path,
    root: Path,
    hash_fn: Callable[[Path], str] = sha256_file,
) -> str:
    """Hash ``path``, or return ``"missing:<relpath>"`` when it does not exist.

    Missing files must not raise: the first ``--dry-run`` runs before any
    upstream stage has produced its artifacts, yet every stage's ``input_hash``
    still has to be computable.  ``root`` is the run root used for the relative
    (posix) path in the sentinel value.
    """

    path = Path(path)
    if not path.exists():
        return "missing:" + _relative_posix(path, root)
    return hash_fn(path)


@dataclass
class StageRecord:
    """Persisted status of one pipeline stage."""

    status: str = "pending"  # pending | running | done | failed
    input_hash: str = ""
    artifacts: List[str] = field(default_factory=list)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None


class MsmState:
    """The contents of ``state.json`` for one MSM run."""

    def __init__(
        self,
        path: Path,
        run_name: str,
        config_hash: str = "",
        tools: Optional[dict] = None,
        seed: Optional[int] = None,
    ):
        self.path = Path(path)
        # The run root is invariant: state.json lives in it.  Deriving it once
        # keeps mark_done (relativisation) and the skip check (existence) from
        # disagreeing about where artifacts live.
        self._root = self.path.parent
        self.run_name = run_name
        self.config_hash = config_hash
        self.tools: Dict[str, dict] = dict(tools or {})
        self.seed: Optional[int] = seed
        self.stages: "Dict[str, StageRecord]" = {}

    @classmethod
    def load(cls, path: Path, run_name: str) -> "MsmState":
        """Load ``state.json``, returning a fresh state when it is absent."""

        path = Path(path)
        state = cls(path, run_name)
        if not path.exists():
            return state

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(
                "state.json is corrupt; remove or restore it"
            ) from exc
        state.run_name = data.get("run_name") or run_name
        state.config_hash = data.get("config_hash") or ""
        state.tools = dict(data.get("tools") or {})
        seed = data.get("seed")
        state.seed = None if seed is None else int(seed)

        for key, raw in (data.get("stages") or {}).items():
            state.stages[key] = StageRecord(
                status=raw.get("status", "pending"),
                input_hash=raw.get("input_hash") or "",
                artifacts=list(raw.get("artifacts") or []),
                started_at=raw.get("started_at"),
                finished_at=raw.get("finished_at"),
                error=raw.get("error"),
            )
        return state

    def set_config_hash(self, config_hash: str) -> None:
        """Record the hash of the run configuration (audit only)."""

        self.config_hash = config_hash

    def stage(self, key: str) -> Optional[StageRecord]:
        """Return the record for ``key``, or ``None`` if it was never seen."""

        return self.stages.get(key)

    def mark_running(self, key: str, input_hash: str) -> None:
        """Mark ``key`` as running.

        Previous artifacts are kept so that a subsequent failure can still
        report what the last successful attempt produced.
        """

        record = self.stages.get(key)
        now = _utc_now()
        if record is None:
            record = StageRecord(status="running", started_at=now)
            self.stages[key] = record
        record.status = "running"
        record.input_hash = input_hash
        record.started_at = now
        record.finished_at = None
        record.error = None

    def mark_done(
        self, key: str, input_hash: str, artifacts: Sequence[object]
    ) -> None:
        """Mark ``key`` done, storing artifacts relative to the run root."""

        record = self.stages.get(key)
        now = _utc_now()
        if record is None:
            record = StageRecord(status="done", started_at=now)
            self.stages[key] = record
        record.status = "done"
        record.input_hash = input_hash
        record.artifacts = [
            _relative_posix(Path(item), self._root) for item in artifacts
        ]
        record.finished_at = now
        record.error = None
        if record.started_at is None:
            record.started_at = now

    def mark_failed(self, key: str, message: str) -> None:
        """Mark ``key`` failed, preserving its previous hash and artifacts."""

        record = self.stages.get(key)
        now = _utc_now()
        if record is None:
            record = StageRecord(status="failed", started_at=now)
            self.stages[key] = record
        record.status = "failed"
        record.error = message
        record.finished_at = now

    def save(self) -> None:
        """Atomically write ``state.json`` (tmp file + ``os.replace``)."""

        payload = {
            "run_name": self.run_name,
            "config_hash": self.config_hash,
            "seed": self.seed,
            "tools": self.tools,
            "stages": {
                key: {
                    "status": record.status,
                    "input_hash": record.input_hash,
                    "artifacts": list(record.artifacts),
                    "started_at": record.started_at,
                    "finished_at": record.finished_at,
                    "error": record.error,
                }
                for key, record in self.stages.items()
            },
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp), str(self.path))


class RunLock:
    """Exclusive advisory lock preventing concurrent runs on one workdir.

    Backed by ``fcntl.flock`` on a lock file; the holder writes its pid so a
    conflicting process can report who is running.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fd: Optional[int] = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pid = _read_pid(fd)
            os.close(fd)
            raise PreflightError("run is locked by pid {}".format(pid))
        # We own the lock: replace any stale pid from a previous run.
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, str(os.getpid()).encode("ascii"))
        self._fd = fd
        return self

    def __exit__(self, *exc) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None


def _read_pid(fd: int) -> str:
    """Read the pid the lock holder wrote, or ``"unknown"`` if unreadable."""

    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 64)
    except OSError:
        return "unknown"
    pid = raw.decode("ascii", errors="replace").strip()
    return pid or "unknown"

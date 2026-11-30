"""Trajectory discovery, time-to-frame conversion, and topology checks.

This is the IO layer shared by every MSM stage.  It deliberately keeps the
heavy optional dependency (``mdtraj``) optional at import time so that
``pdb-md msm --help`` still works on a core install; functions that need
``mdtraj`` raise :class:`PreflightError` when it is missing.

Two distinct notions of time are kept apart:

* :func:`resolve_trajectories` + :func:`build_time_meta` inspect the input
  trajectories once and produce a :class:`TimeMeta` describing the frame
  spacing, per-trajectory frame counts after trimming/striding, and the total
  simulated time in nanoseconds.
* :func:`iter_chunks` streams coordinates.  It is purely mechanical: it does
  *not* apply ``start_ns``/``end_ns`` trimming.  Callers that need trimming
  use the frame counts in :class:`TimeMeta` to skip or stop.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from .config import InputConfig
from .errors import PreflightError

try:  # optional dependency; imported lazily in spirit via this guarded import
    import mdtraj as md
except ImportError:  # pragma: no cover - exercised only without the msm extra
    md = None


#: Frames per chunk yielded by :func:`iter_chunks`.
_CHUNK_FRAMES = 100

#: Frames per chunk used when only time metadata is needed.  Large enough to
#: amortize per-chunk overhead, small enough to keep memory bounded.
_TIME_CHUNK_FRAMES = 1000

#: Minimum tolerance for "uniform spacing" inside one trajectory, in ps.
_DT_ATOL_PS = 1e-3

#: Tolerance for the frame spacing to agree across trajectories, in ps.
_DT_CROSS_ATOL_PS = 1e-6


@dataclass(frozen=True)
class TimeMeta:
    """Time description of the configured trajectories.

    ``dt_ps`` is the raw frame spacing; ``dt_ps_effective`` additionally
    accounts for ``input.stride``.  ``frames_per_traj`` holds the number of
    frames actually used per trajectory after ``start_ns``/``end_ns`` trimming
    and striding.
    """

    dt_ps: float
    dt_ps_effective: float
    frames_per_traj: Tuple[int, ...]
    total_ns: float

    def to_dict(self) -> dict:
        """Return a JSON-serialisable representation (``frames_per_traj`` as a list)."""

        return {
            "dt_ps": float(self.dt_ps),
            "dt_ps_effective": float(self.dt_ps_effective),
            "frames_per_traj": [int(count) for count in self.frames_per_traj],
            "total_ns": float(self.total_ns),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "TimeMeta":
        """Rebuild a :class:`TimeMeta` from :meth:`to_dict` output."""

        return cls(
            dt_ps=float(data["dt_ps"]),
            dt_ps_effective=float(data["dt_ps_effective"]),
            frames_per_traj=tuple(int(count) for count in data["frames_per_traj"]),
            total_ns=float(data["total_ns"]),
        )

    def lag_frames(self, lag_ns: float) -> int:
        """Convert a lag in nanoseconds to a whole number of effective frames.

        Raises :class:`PreflightError` when the lag is shorter than one
        effective frame, since such a lag cannot be represented.
        """

        frames = int(round(lag_ns * 1000.0 / self.dt_ps_effective))
        if frames == 0:
            raise PreflightError(
                "lag of {} ns is shorter than the effective frame spacing "
                "of {} ps (need at least one frame)".format(
                    lag_ns, self.dt_ps_effective
                )
            )
        return frames


def _require_mdtraj():
    if md is None:
        raise PreflightError(
            "mdtraj is required to read trajectories",
            hint="pip install 'pdb-md[msm]'",
        )
    return md


def load_topology(path: Path) -> "md.Topology":
    """Load an mdtraj-readable topology file, wrapping failures.

    The caller gets :class:`PreflightError` (not mdtraj's own exception) for a
    missing or unreadable structure file, so the CLI can report it uniformly.
    """

    mdtraj = _require_mdtraj()
    path = Path(path)
    if not path.is_file():
        raise PreflightError("topology file not found: {}".format(path))
    try:
        return mdtraj.load_topology(str(path))
    except Exception as exc:
        raise PreflightError(
            "cannot read topology {}: {}".format(path, exc)
        ) from exc


def load_first_frame(paths: Sequence[Path], top: "md.Topology") -> "md.Trajectory":
    """Return a one-frame trajectory read from the first of ``paths``."""

    mdtraj = _require_mdtraj()
    paths = [Path(path) for path in paths]
    if not paths:
        raise PreflightError(
            "no trajectories available to provide an RMSD reference frame"
        )
    chunks = None
    try:
        chunks = mdtraj.iterload(str(paths[0]), top=top, chunk=1)
        first = next(chunks)
    except StopIteration as exc:
        raise PreflightError(
            "trajectory has no frames: {}".format(paths[0])
        ) from exc
    except Exception as exc:
        raise PreflightError(
            "cannot read the first frame of {}: {}".format(paths[0], exc)
        ) from exc
    finally:
        close = getattr(chunks, "close", None)
        if close is not None:
            close()
    return first[0]


def resolve_trajectories(cfg: InputConfig, root: Path) -> List[Path]:
    """Expand ``cfg.trajectories`` globs against ``root``, sorted and deduped.

    Each entry is a glob pattern; absolute patterns are honoured as-is, while
    relative patterns are resolved under ``root``.  A pattern matching zero
    files raises :class:`PreflightError` naming that pattern.
    """

    base = Path(root)
    matches = set()
    for pattern in cfg.trajectories:
        candidate = Path(pattern)
        if candidate.is_absolute():
            found = sorted(candidate.parent.glob(candidate.name))
        else:
            found = sorted(base.glob(pattern))
        if not found:
            raise PreflightError(
                "trajectory pattern matched no files: {!r} (searched under "
                "{})".format(pattern, base)
            )
        matches.update(found)
    return sorted(matches)


def _glob_without_raising(pattern: str, base: Path) -> List[Path]:
    """Expand one trajectory pattern without ever raising, plus a recursive scan.

    The caller also checks the literal resolved path, so a trajectory that does
    not exist yet is still considered.  This helper adds the files the pattern
    actually matches and, for relative patterns, the same pattern found
    anywhere below ``base``.  The recursive companion is what catches replicas
    nested under ``06_prod`` when the configured pattern is written relative to
    a higher run-tree directory (for example ``rep*/*.xtc``).
    """

    candidate = Path(pattern)
    if candidate.is_absolute():
        searches = [(candidate.parent, candidate.name)]
    else:
        searches = [(base, pattern)]
        if not pattern.startswith("**/"):
            searches.append((base, "**/" + pattern))

    matches = set()
    for directory, search in searches:
        try:
            matches.update(directory.glob(search))
        except OSError:
            # Unreadable directories must not turn a warning check into an
            # error; the literal-path fallback still runs in the caller.
            continue
    return sorted(matches)


def pbc_warnings(cfg: InputConfig, root: Path) -> List[str]:
    """Return human-readable warnings about periodic-boundary handling.

    Two situations warrant a warning:

    * ``input.pbc_state == "raw"`` -- the caller knows the coordinates are
      still periodic and featurization would measure across periodic images.
    * a configured trajectory lives under a ``06_prod`` directory -- that is
      the raw production output of a ``pdb-md md`` run, which is not made whole
      or centered yet.

    Each pattern is checked both literally (so a path that does not exist yet
    is still caught) and by non-raising glob expansion (so wildcard patterns
    that select files below ``06_prod`` are caught).  Wildcard expansion never
    raises on an empty match or an unreadable directory.  The offending path is
    included in the message for warnings caused by trajectories.
    """

    warnings: List[str] = []

    if cfg.pbc_state == "raw":
        warnings.append(
            "PBC: input.pbc_state is 'raw'; trajectories must be made whole "
            "and centered (e.g. by md 07_pbc) before MSM featurization"
        )

    base = Path(root)
    seen = set()
    for pattern in cfg.trajectories:
        candidate = Path(pattern)
        literal = candidate if candidate.is_absolute() else base / candidate
        for resolved in [literal] + _glob_without_raising(pattern, base):
            if "06_prod" not in resolved.parts:
                continue
            text = resolved.as_posix()
            if text in seen:
                continue
            seen.add(text)
            warnings.append(
                "PBC: trajectory {} is under 06_prod; production output is "
                "still periodic -- use 07_pbc (or set pbc_state: corrected) "
                "instead".format(text)
            )

    return warnings


def _time_scale(time_unit: str) -> float:
    """Return the factor converting the input time unit to picoseconds."""

    return 1000.0 if time_unit == "ns" else 1.0


def _fallback_dt(cfg: InputConfig) -> float:
    """Use ``input.dt_ps`` when a trajectory carries no usable time array.

    ``input.dt_ps`` is already in picoseconds, so it is *not* rescaled by
    ``time_unit`` (that factor applies only to the trajectory's ``time``
    array).
    """

    if cfg.dt_ps is None:
        raise PreflightError(
            "cannot infer the time step: trajectory has no usable time array "
            "and input.dt_ps is not set"
        )
    dt_ps = float(cfg.dt_ps)
    if not dt_ps > 0:
        raise PreflightError(
            "input.dt_ps must be positive (got {})".format(cfg.dt_ps)
        )
    return dt_ps


def _uniformity_tolerance(values: np.ndarray) -> float:
    """Tolerance for uniform spacing, widened for float32 XTC timestamps.

    XTC stores time as float32, so the quantization of a timestamp near
    ``values.max()`` bounds the precision of any diff.  Four float32 ULPs
    comfortably cover the jitter of valid data while still rejecting genuinely
    irregular spacing.
    """

    try:
        spacing = float(np.spacing(np.float32(float(values.max()))))
    except (OverflowError, ValueError):  # pragma: no cover - pathological input
        spacing = 0.0
    return max(_DT_ATOL_PS, 4.0 * spacing)


def _trajectory_spacing(
    time: Optional[Any], cfg: InputConfig, path: Path
) -> Tuple[float, Optional[np.ndarray]]:
    """Return ``(dt_ps, diffs)`` for one trajectory.

    ``diffs`` is ``None`` when the fallback ``input.dt_ps`` had to be used.
    """

    if time is not None:
        values = np.asarray(time, dtype=float)
    else:
        values = np.asarray([], dtype=float)

    if values.size == 0 or np.all(values == 0.0):
        return _fallback_dt(cfg), None

    values = values * _time_scale(cfg.time_unit)
    diffs = np.diff(values)
    if diffs.size == 0:
        # A single frame carries no spacing information; fall back to config.
        return _fallback_dt(cfg), None

    dt_ps = float(np.median(diffs))
    tolerance = _uniformity_tolerance(values)
    if not dt_ps > 0 or not np.allclose(
        diffs, dt_ps, rtol=0.0, atol=tolerance
    ):
        raise PreflightError(
            "time step is not uniform in {}: spacings range from {} to {} ps".format(
                path, float(np.min(diffs)), float(np.max(diffs))
            )
        )
    return dt_ps, diffs


def build_time_meta(
    cfg: InputConfig, root: Path, top: "md.Topology"
) -> TimeMeta:
    """Read each trajectory's time array and derive a :class:`TimeMeta`.

    The raw frame spacing is the median of all within-trajectory spacings; it
    must be uniform inside each trajectory (float32-aware tolerance) and agree
    across trajectories (``1e-6`` ps).  ``time_unit`` of ``"ns"`` scales the
    stored array by 1000; ``"auto"``/``"ps"`` treat it as picoseconds.  When
    the time array is missing, empty, or all zeros, ``input.dt_ps`` is
    required (it already is in picoseconds, so it is never rescaled).

    Coordinates are streamed with ``mdtraj.iterload`` so only the time arrays
    and frame counts are retained; full trajectories are never held in memory.

    ``start_ns``/``end_ns`` are applied per trajectory by frame index, then
    ``input.stride`` reduces the frame count.
    """

    mdtraj = _require_mdtraj()
    paths = resolve_trajectories(cfg, root)
    if not paths:
        raise PreflightError(
            "no trajectories to read: input.trajectories produced no files"
        )

    dt_values: List[float] = []
    all_diffs: List[np.ndarray] = []
    frame_counts: List[int] = []

    for path in paths:
        time_chunks: List[np.ndarray] = []
        n_frames = 0
        for chunk in mdtraj.iterload(
            str(path), top=top, chunk=_TIME_CHUNK_FRAMES
        ):
            n_frames += int(chunk.n_frames)
            chunk_time = getattr(chunk, "time", None)
            if chunk_time is not None:
                time_chunks.append(np.asarray(chunk_time, dtype=float))
        time = np.concatenate(time_chunks) if time_chunks else None

        dt_ps, diffs = _trajectory_spacing(time, cfg, path)
        dt_values.append(dt_ps)
        if diffs is not None:
            all_diffs.append(diffs)
        frame_counts.append(n_frames)

    for index in range(1, len(dt_values)):
        if abs(dt_values[index] - dt_values[0]) > _DT_CROSS_ATOL_PS:
            raise PreflightError(
                "time step differs between trajectories: {} ps vs {} ps".format(
                    dt_values[0], dt_values[index]
                )
            )

    if all_diffs:
        dt_ps = float(np.median(np.concatenate(all_diffs)))
    else:
        dt_ps = float(np.median(dt_values))
    if not dt_ps > 0:
        raise PreflightError("time step must be positive (got {} ps)".format(dt_ps))

    dt_ps_effective = dt_ps * float(cfg.stride)

    frames_per_traj: List[int] = []
    for n_frames in frame_counts:
        start_frame = (
            0
            if cfg.start_ns is None
            else int(round(cfg.start_ns * 1000.0 / dt_ps))
        )
        stop_frame = (
            n_frames
            if cfg.end_ns is None
            else int(round(cfg.end_ns * 1000.0 / dt_ps))
        )
        start_frame = min(max(start_frame, 0), n_frames)
        stop_frame = min(max(stop_frame, 0), n_frames)
        frames_per_traj.append(len(range(start_frame, stop_frame, cfg.stride)))

    total_ns = sum(frames_per_traj) * dt_ps_effective / 1000.0

    return TimeMeta(
        dt_ps=dt_ps,
        dt_ps_effective=dt_ps_effective,
        frames_per_traj=tuple(frames_per_traj),
        total_ns=total_ns,
    )


def _element_symbol(atom: Any) -> Optional[str]:
    element = getattr(atom, "element", None)
    return getattr(element, "symbol", None)


def _element_sequence(topology: Any) -> Tuple[Optional[str], ...]:
    return tuple(_element_symbol(atom) for atom in topology.atoms)


def _format_elements(symbols: Sequence[Optional[str]]) -> str:
    return ",".join(symbol if symbol else "?" for symbol in symbols)


def check_topology_matches(top: "md.Topology", traj: "md.Trajectory") -> None:
    """Raise :class:`PreflightError` if atom count or elements differ."""

    top_count = int(top.n_atoms)
    traj_count = int(traj.n_atoms)
    top_symbols = _element_sequence(top)
    traj_symbols = _element_sequence(traj.topology)

    if top_count != traj_count:
        raise PreflightError(
            "topology mismatch: topology has {} atoms ({}) but trajectory has "
            "{} atoms ({})".format(
                top_count,
                _format_elements(top_symbols),
                traj_count,
                _format_elements(traj_symbols),
            )
        )

    if top_symbols != traj_symbols:
        raise PreflightError(
            "topology mismatch: atom elements differ (topology {} atoms: {}; "
            "trajectory {} atoms: {})".format(
                top_count,
                _format_elements(top_symbols),
                traj_count,
                _format_elements(traj_symbols),
            )
        )


def iter_chunks(
    paths: Sequence[Path], top: "md.Topology", stride: int
) -> Iterator[Tuple[int, "md.Trajectory"]]:
    """Stream ``(traj_index, chunk)`` pairs over ``paths``.

    ``traj_index`` is the position of the trajectory in ``paths`` (same order
    as :func:`resolve_trajectories`).  This function is purely mechanical and
    does **not** trim to ``start_ns``/``end_ns``; callers rely on the
    per-trajectory frame counts in :class:`TimeMeta` to decide what to keep.
    """

    mdtraj = _require_mdtraj()
    for index, path in enumerate(paths):
        for chunk in mdtraj.iterload(
            str(path), top=top, stride=stride, chunk=_CHUNK_FRAMES
        ):
            yield index, chunk

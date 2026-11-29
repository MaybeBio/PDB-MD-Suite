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

#: Tolerance for "uniform spacing" inside one trajectory, in ps.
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


def _time_scale(time_unit: str) -> float:
    """Return the factor converting the input time unit to picoseconds."""

    return 1000.0 if time_unit == "ns" else 1.0


def _fallback_dt(cfg: InputConfig) -> float:
    """Use ``input.dt_ps`` when a trajectory carries no usable time array."""

    if cfg.dt_ps is None:
        raise PreflightError(
            "cannot infer the time step: trajectory has no usable time array "
            "and input.dt_ps is not set"
        )
    dt_ps = float(cfg.dt_ps) * _time_scale(cfg.time_unit)
    if not dt_ps > 0:
        raise PreflightError(
            "input.dt_ps must be positive (got {})".format(cfg.dt_ps)
        )
    return dt_ps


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
    if not dt_ps > 0 or not np.allclose(diffs, dt_ps, atol=_DT_ATOL_PS):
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
    must be uniform inside each trajectory (``atol=1e-3`` ps) and agree across
    trajectories (``1e-6`` ps).  ``time_unit`` of ``"ns"`` scales the stored
    array by 1000; ``"auto"``/``"ps"`` treat it as picoseconds.  When the time
    array is missing, empty, or all zeros, ``input.dt_ps`` is required.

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
        traj = mdtraj.load(str(path), top=top)
        n_frames = int(traj.n_frames)
        dt_ps, diffs = _trajectory_spacing(getattr(traj, "time", None), cfg, path)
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

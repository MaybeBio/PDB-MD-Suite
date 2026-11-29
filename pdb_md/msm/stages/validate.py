"""``validate`` stage: ITS grid, GMRQ cross-validation, and C-K diagnostics.

The stage is a *diagnostic* pass.  It consumes only ``features/`` (via
``manifest.json`` and ``time_meta.json``), re-runs tICA, clustering, and MSM
estimation for every grid point, and writes only below ``<root>/validate``.
It never touches ``tica/``, ``cluster/`` or ``msm/``.

Grid
----
``for dim in validate.dim_grid: for n_microstates in validate.microstate_grid:
for lag_ns in validate.lag_grid_ns``.  Each point is discretized from the same
featurized array, trimmed to its largest connected set with
:func:`~pdb_md.msm.msmcore.trim_to_largest_connected`, and scored.

Artifacts
---------
* ``validate/its_grid.csv`` -- one row per grid point: ``dim,n_microstates,
  lag_ns,lag_frames,n_states_connected,timescale_ns_1,...``.  The stationary
  column returned by the backend is dropped and the remaining timescales are
  converted from frames to nanoseconds with ``dt_ps_effective / 1000``.
* ``validate/gmrq.csv`` -- one row per fold per grid point:
  ``dim,n_microstates,lag_ns,fold,score``.
* ``validate/selection.json`` -- the recommended grid point (highest median
  GMRQ; ties break to the longest leading timescale, then the smaller ``dim``)
  plus the criteria used.
* ``validate/ck.csv`` -- Chapman-Kolmogorov curves at the recommended point,
  one row per macrostate pair per lag multiple (the lag-zero row is skipped).
  ``lag_multiple`` is derived from the backend's ``lagtimes`` divided by the
  base lag, so non-consecutive ``validate.ck_lags`` keep their configured
  values.  ``msm_prob`` is the base-model prediction (deeptime
  ``predictions``) and ``md_prob`` the per-lag data estimate (deeptime
  ``estimates``).  When ``validate.bootstrap > 0`` and there are at least two
  trajectories, the transition probabilities are bootstrapped over
  trajectories and the 2.5/97.5 percentiles fill ``ci_low``/``ci_high``;
  otherwise both are NaN.  How many metastable sets were actually used (the
  configured count can exceed the connected state count) is recorded in
  ``selection.json`` under ``criteria.ck``.

A grid point that cannot be discretized (for example ``n_microstates`` larger
than the number of frames) is skipped instead of aborting the whole
diagnostic, so a coarse grid stays usable on short trajectories.
"""

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..config import MsmRunConfig
from ..errors import MsmError, PreflightError
from ..features import FeatureManifest
from ..io import TimeMeta
from ..msmcore import trim_to_largest_connected
from ..state import file_fingerprint, hash_or_missing, sha256_parts

#: Maximum number of implied timescales reported per grid point.
_MAX_ITS_COLUMNS = 10

#: Artifact file names (relative to ``<root>/validate``).
_ARTIFACTS = ("its_grid.csv", "gmrq.csv", "selection.json", "ck.csv")


# ---------------------------------------------------------------------------
# Small IO helpers
# ---------------------------------------------------------------------------


def _load_time_meta(path: Path) -> TimeMeta:
    return TimeMeta.from_dict(json.loads(Path(path).read_text()))


def _load_feature_matrix(root: Path) -> np.ndarray:
    """Concatenate the per-block arrays in manifest order."""

    features_root = Path(root) / "features"
    manifest = FeatureManifest.load(features_root / "manifest.json")
    columns: List[np.ndarray] = []
    for entry in manifest.blocks:
        path = features_root / "{}.npy".format(entry["name"])
        if not path.is_file():
            raise PreflightError("feature artifact missing: {}".format(path))
        columns.append(np.load(path))
    if columns:
        return np.concatenate(columns, axis=1)
    return np.zeros((0, 0), dtype=np.float32)


def _split_rows(
    matrix: np.ndarray, frames_per_traj: Sequence[int]
) -> List[np.ndarray]:
    """Split concatenated rows into one array per trajectory."""

    pieces: List[np.ndarray] = []
    start = 0
    for count in frames_per_traj:
        stop = start + int(count)
        pieces.append(matrix[start:stop])
        start = stop
    if start != int(matrix.shape[0]):
        raise PreflightError(
            "row count ({}) does not match time_meta frames ({})".format(
                matrix.shape[0], start
            )
        )
    return pieces


def _split_labels(
    labels: np.ndarray, frames_per_traj: Sequence[int]
) -> List[np.ndarray]:
    """Split a flat label vector into one discrete trajectory per input."""

    pieces = _split_rows(np.asarray(labels).reshape(-1, 1), frames_per_traj)
    return [np.asarray(piece[:, 0], dtype=np.intp) for piece in pieces]


def _discretize(
    backend: Any,
    cfg: MsmRunConfig,
    features: List[np.ndarray],
    frames_per_traj: Sequence[int],
    dim: int,
    n_microstates: int,
    lag_frames: int,
) -> Tuple[List[np.ndarray], np.ndarray]:
    """Project, cluster, split, and trim one grid point."""

    projection = np.asarray(
        backend.tica(features, lag_frames, int(dim)), dtype=float
    )
    labels, _centers = backend.cluster(
        projection, cfg.cluster.method, int(n_microstates), int(cfg.seed)
    )
    dtrajs = _split_labels(np.asarray(labels, dtype=np.intp), frames_per_traj)
    return trim_to_largest_connected(dtrajs, int(n_microstates))


def _finite_median(values: Sequence[float]) -> float:
    finite = [float(value) for value in values if np.isfinite(value)]
    if not finite:
        return float("nan")
    return float(np.median(finite))


def _write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(header))
        for row in rows:
            writer.writerow(list(row))


# ---------------------------------------------------------------------------
# Stage
# ---------------------------------------------------------------------------


class ValidateStage:
    """Score a tICA/cluster/MSM hyperparameter grid and recommend a point."""

    key = "validate"
    deps = ("featurize",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        validate_root = Path(root) / "validate"
        return [validate_root / name for name in _ARTIFACTS]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        features_root = Path(root) / "features"
        parts = [
            sha256_parts(
                [
                    asdict(cfg.validate),
                    cfg.cluster.method,
                    int(cfg.seed),
                    bool(cfg.msm.reversible),
                    asdict(cfg.macro),
                ]
            )
        ]
        for name in ("manifest.json", "time_meta.json"):
            parts.append(hash_or_missing(features_root / name, root))
        for path in sorted(features_root.glob("*.npy")):
            parts.append(hash_or_missing(path, root, hash_fn=file_fingerprint))
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)
        backend = ctx.backend

        time_meta = _load_time_meta(root / "features" / "time_meta.json")
        frames_per_traj = time_meta.frames_per_traj
        features_per_traj = _split_rows(
            _load_feature_matrix(root), frames_per_traj
        )
        dt_ns = float(time_meta.dt_ps_effective) / 1000.0

        records: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        n_grid_configured = (
            len(cfg.validate.dim_grid)
            * len(cfg.validate.microstate_grid)
            * len(cfg.validate.lag_grid_ns)
        )

        for dim in cfg.validate.dim_grid:
            for n_microstates in cfg.validate.microstate_grid:
                for lag_ns in cfg.validate.lag_grid_ns:
                    lag_frames = time_meta.lag_frames(lag_ns)
                    try:
                        remapped, state_map = _discretize(
                            backend,
                            cfg,
                            features_per_traj,
                            frames_per_traj,
                            int(dim),
                            int(n_microstates),
                            lag_frames,
                        )
                    except MsmError as exc:
                        # This grid point cannot be discretized (e.g. more
                        # microstates than frames); record it and continue.
                        skipped.append(
                            {
                                "dim": int(dim),
                                "n_microstates": int(n_microstates),
                                "lag_ns": float(lag_ns),
                                "reason": str(exc),
                            }
                        )
                        continue

                    timescales = self._timescales(
                        backend, cfg, remapped, lag_frames, dt_ns
                    )
                    scores = self._gmrq_scores(
                        backend, cfg, remapped, lag_frames
                    )

                    records.append(
                        {
                            "dim": int(dim),
                            "n_microstates": int(n_microstates),
                            "lag_ns": float(lag_ns),
                            "lag_frames": int(lag_frames),
                            "n_states_connected": int(state_map.size),
                            "timescales": timescales,
                            "scores": scores,
                            "median_gmrq": _finite_median(scores),
                        }
                    )

        if not records:
            raise PreflightError(
                "validate could not discretize any grid point; check "
                "validate.microstate_grid against the trajectory length"
            )

        best = self._select(records)
        validate_root = root / "validate"
        validate_root.mkdir(parents=True, exist_ok=True)

        self._write_its_grid(validate_root / "its_grid.csv", records)
        self._write_gmrq(validate_root / "gmrq.csv", records)
        ck_info = self._write_ck(
            validate_root / "ck.csv",
            backend,
            cfg,
            features_per_traj,
            frames_per_traj,
            best,
        )
        self._write_selection(
            validate_root / "selection.json",
            cfg,
            records,
            best,
            ck_info,
            skipped,
            n_grid_configured,
        )

    # -- per-point measurements -------------------------------------------

    @staticmethod
    def _timescales(
        backend: Any,
        cfg: MsmRunConfig,
        remapped: List[np.ndarray],
        lag_frames: int,
        dt_ns: float,
    ) -> np.ndarray:
        """Return the non-stationary timescales in nanoseconds."""

        try:
            model = backend.msm(remapped, lag_frames, bool(cfg.msm.reversible))
            n_eigs = min(_MAX_ITS_COLUMNS, int(model.tpm.shape[0]))
            raw = np.asarray(
                backend.its(remapped, [int(lag_frames)], n_eigs=n_eigs),
                dtype=float,
            )
        except MsmError:
            return np.zeros((0,), dtype=float)

        # Column 0 is the stationary timescale (inf); drop it and convert
        # frames -> nanoseconds.
        values = raw[0, 1:] * dt_ns
        values = np.asarray(values, dtype=float)
        values[~np.isfinite(values)] = np.nan
        return values

    @staticmethod
    def _gmrq_scores(
        backend: Any,
        cfg: MsmRunConfig,
        remapped: List[np.ndarray],
        lag_frames: int,
    ) -> List[float]:
        try:
            result = backend.gmrq(
                remapped,
                int(lag_frames),
                folds=int(cfg.validate.gmrq_folds),
                score_dim=int(cfg.validate.gmrq_score_dim),
                seed=int(cfg.seed),
                train_fraction=float(cfg.validate.gmrq_train_fraction),
            )
        except MsmError:
            return []
        return [float(score) for score in result.get("scores", [])]

    @staticmethod
    def _select(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """Pick the recommended point.

        Primary key: highest median GMRQ.  Ties break to the longest leading
        timescale, then the smallest ``dim``; the remaining fields make the
        choice deterministic.
        """

        def _key(record: Dict[str, Any]):
            median = record["median_gmrq"]
            timescale = (
                float(record["timescales"][0])
                if record["timescales"].size
                else float("nan")
            )
            median_key = median if np.isfinite(median) else -np.inf
            timescale_key = timescale if np.isfinite(timescale) else -np.inf
            return (
                -median_key,
                -timescale_key,
                record["dim"],
                record["n_microstates"],
                record["lag_ns"],
            )

        return min(records, key=_key)

    # -- artifact writers --------------------------------------------------

    @staticmethod
    def _write_its_grid(path: Path, records: Sequence[Dict[str, Any]]) -> None:
        width = max((record["timescales"].size for record in records), default=0)
        header = [
            "dim",
            "n_microstates",
            "lag_ns",
            "lag_frames",
            "n_states_connected",
        ] + ["timescale_ns_{}".format(index + 1) for index in range(width)]

        rows: List[List[Any]] = []
        for record in records:
            values = np.full(width, np.nan, dtype=float)
            values[: record["timescales"].size] = record["timescales"]
            rows.append(
                [
                    record["dim"],
                    record["n_microstates"],
                    record["lag_ns"],
                    record["lag_frames"],
                    record["n_states_connected"],
                ]
                + [float(value) for value in values]
            )
        _write_csv(path, header, rows)

    @staticmethod
    def _write_gmrq(path: Path, records: Sequence[Dict[str, Any]]) -> None:
        header = ["dim", "n_microstates", "lag_ns", "fold", "score"]
        rows: List[List[Any]] = []
        for record in records:
            for fold, score in enumerate(record["scores"]):
                rows.append(
                    [
                        record["dim"],
                        record["n_microstates"],
                        record["lag_ns"],
                        fold,
                        float(score),
                    ]
                )
        _write_csv(path, header, rows)

    @staticmethod
    def _write_selection(
        path: Path,
        cfg: MsmRunConfig,
        records: Sequence[Dict[str, Any]],
        best: Dict[str, Any],
        ck_info: Dict[str, Any],
        skipped: Sequence[Dict[str, Any]],
        n_grid_configured: int,
    ) -> None:
        timescale = (
            float(best["timescales"][0])
            if best["timescales"].size
            else float("nan")
        )
        payload = {
            "recommended": {
                "dim": int(best["dim"]),
                "n_microstates": int(best["n_microstates"]),
                "lag_ns": float(best["lag_ns"]),
            },
            "criteria": {
                "metric": "median_gmrq",
                "tie_break": [
                    "longest_timescale_ns_1",
                    "smallest_dim",
                    "smallest_n_microstates",
                    "smallest_lag_ns",
                ],
                "n_grid_configured": int(n_grid_configured),
                "n_grid_evaluated": len(records),
                "n_grid_points": len(records),
                "skipped_points": list(skipped),
                "ck": dict(ck_info),
                "median_gmrq": float(best["median_gmrq"]),
                "timescale_ns_1": timescale,
                "gmrq_folds": int(cfg.validate.gmrq_folds),
                "gmrq_score_dim": int(cfg.validate.gmrq_score_dim),
            },
        }
        path.write_text(json.dumps(payload, indent=2) + "\n")

    def _write_ck(
        self,
        path: Path,
        backend: Any,
        cfg: MsmRunConfig,
        features_per_traj: List[np.ndarray],
        frames_per_traj: Sequence[int],
        best: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Write ``ck.csv`` and return the metastable-set bookkeeping.

        The returned mapping has ``requested_n_metastable``,
        ``used_n_metastable`` and a ``status`` of ``"ok"`` (the requested count
        was used), ``"reduced"`` (a smaller feasible count was used) or
        ``"insufficient_states"`` (no C-K test with at least two sets is
        possible; the CSV holds only its header).
        """

        header = [
            "macrostate_i",
            "macrostate_j",
            "lag_multiple",
            "msm_prob",
            "md_prob",
            "ci_low",
            "ci_high",
        ]
        n_microstates = int(best["n_microstates"])
        requested = int(cfg.macro.n_macrostates or min(10, n_microstates))
        info: Dict[str, Any] = {
            "requested_n_metastable": requested,
            "used_n_metastable": 0,
            "status": "insufficient_states",
        }

        ck_lags = [int(multiple) for multiple in cfg.validate.ck_lags]
        if not ck_lags:
            _write_csv(path, header, [])
            return info

        lag_frames = int(best["lag_frames"])
        dim = int(best["dim"])
        remapped, state_map = _discretize(
            backend,
            cfg,
            features_per_traj,
            frames_per_traj,
            dim,
            n_microstates,
            lag_frames,
        )
        n_connected = int(state_map.size)

        # PCCA needs at least two sets and cannot exceed the number of states
        # in the connected set.  Degenerate spectra can also fail at a larger
        # set count, so step down until one succeeds.
        ck_result = None
        n_metastable = 0
        for candidate in range(min(requested, n_connected), 1, -1):
            try:
                ck_result = backend.ck(
                    remapped, lag_frames, ck_lags, candidate
                )
                n_metastable = candidate
                break
            except MsmError:
                continue

        if ck_result is None:
            _write_csv(path, header, [])
            return info

        info["used_n_metastable"] = n_metastable
        info["status"] = "ok" if n_metastable == requested else "reduced"

        # deeptime names the base-model prediction ``predictions`` and the
        # per-lag estimate from the data ``estimates``: ``msm_prob`` is the
        # former, ``md_prob`` the latter.
        estimates = np.real(np.asarray(ck_result["estimates"], dtype=float))
        predictions = np.real(np.asarray(ck_result["predictions"], dtype=float))
        lagtimes = np.asarray(
            ck_result.get("lagtimes", np.arange(estimates.shape[0])), dtype=int
        )
        # Row 0 is the lag-zero identity reference; skip it.
        n_lag_rows = max(0, int(estimates.shape[0]) - 1)

        ci_low = np.full(estimates.shape, np.nan, dtype=float)
        ci_high = np.full(estimates.shape, np.nan, dtype=float)
        if int(cfg.validate.bootstrap) > 0 and len(features_per_traj) >= 2:
            ci_low, ci_high = self._bootstrap_ck(
                backend,
                cfg,
                features_per_traj,
                frames_per_traj,
                dim,
                n_microstates,
                lag_frames,
                ck_lags,
                n_metastable,
                estimates.shape,
            )

        rows: List[List[Any]] = []
        for row in range(1, n_lag_rows + 1):
            # ``lagtimes`` is in frames and sorted by the backend, so dividing
            # by the base lag recovers the configured multiple (not the loop
            # index).  Fall back to the index if lagtimes is unavailable.
            if row < lagtimes.size and lag_frames >= 1:
                lag_multiple = int(lagtimes[row] // lag_frames)
            else:  # pragma: no cover - backends always return lagtimes
                lag_multiple = row
            for i in range(estimates.shape[1]):
                for j in range(estimates.shape[2]):
                    rows.append(
                        [
                            i,
                            j,
                            lag_multiple,
                            float(predictions[row, i, j]),
                            float(estimates[row, i, j]),
                            float(ci_low[row, i, j]),
                            float(ci_high[row, i, j]),
                        ]
                    )
        _write_csv(path, header, rows)
        return info

    def _bootstrap_ck(
        self,
        backend: Any,
        cfg: MsmRunConfig,
        features_per_traj: List[np.ndarray],
        frames_per_traj: Sequence[int],
        dim: int,
        n_microstates: int,
        lag_frames: int,
        ck_lags: List[int],
        n_metastable: int,
        shape: Tuple[int, ...],
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Resample trajectories and return 2.5/97.5 percentile CK curves.

        The percentiles describe the per-lag data estimate (deeptime
        ``estimates`` / ``md_prob``): resampling trajectories perturbs the
        empirical curve, whereas the base-model prediction is held fixed.
        """

        rng = np.random.default_rng(int(cfg.seed))
        n_trajectories = len(features_per_traj)
        samples: List[np.ndarray] = []

        for _ in range(int(cfg.validate.bootstrap)):
            indices = rng.integers(0, n_trajectories, size=n_trajectories)
            features = [features_per_traj[index] for index in indices]
            frames = [frames_per_traj[index] for index in indices]
            try:
                remapped, _state_map = _discretize(
                    backend,
                    cfg,
                    features,
                    frames,
                    dim,
                    n_microstates,
                    lag_frames,
                )
                result = backend.ck(
                    remapped, lag_frames, ck_lags, n_metastable
                )
                estimate = np.real(
                    np.asarray(result["estimates"], dtype=float)
                )
            except MsmError:
                # A bootstrap resample can lose connectivity; skip it rather
                # than abort the whole diagnostic.
                continue
            if estimate.shape == shape:
                samples.append(estimate)

        if not samples:
            return (
                np.full(shape, np.nan, dtype=float),
                np.full(shape, np.nan, dtype=float),
            )
        stacked = np.stack(samples)
        with np.errstate(invalid="ignore"):
            low = np.nanpercentile(stacked, 2.5, axis=0)
            high = np.nanpercentile(stacked, 97.5, axis=0)
        return low, high

    # -- verification ------------------------------------------------------

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        validate_root = Path(root) / "validate"
        for name in _ARTIFACTS:
            path = validate_root / name
            if not path.is_file():
                raise PreflightError(
                    "validate artifact missing: {}".format(path)
                )

        try:
            payload = json.loads((validate_root / "selection.json").read_text())
        except (OSError, ValueError) as exc:
            raise PreflightError(
                "validate selection.json is not valid JSON: {}".format(exc)
            ) from exc

        recommended = payload.get("recommended")
        if not isinstance(recommended, dict):
            raise PreflightError(
                "validate selection.json is missing a 'recommended' mapping"
            )

        try:
            dim = int(recommended["dim"])
            n_microstates = int(recommended["n_microstates"])
            lag_ns = float(recommended["lag_ns"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PreflightError(
                "validate selection.json has an invalid 'recommended' entry: "
                "{}".format(exc)
            ) from exc

        if dim not in cfg.validate.dim_grid:
            raise PreflightError(
                "validate recommended dim {} is not in validate.dim_grid".format(dim)
            )
        if n_microstates not in cfg.validate.microstate_grid:
            raise PreflightError(
                "validate recommended n_microstates {} is not in "
                "validate.microstate_grid".format(n_microstates)
            )
        if not any(
            np.isclose(lag_ns, float(candidate))
            for candidate in cfg.validate.lag_grid_ns
        ):
            raise PreflightError(
                "validate recommended lag_ns {} is not in validate.lag_grid_ns".format(
                    lag_ns
                )
            )

        # A header-only ck.csv is legitimate only when no C-K test with at
        # least two metastable sets was possible; anything else is a bug.
        criteria = payload.get("criteria")
        ck_status = None
        if isinstance(criteria, dict):
            ck_info = criteria.get("ck")
            if isinstance(ck_info, dict):
                ck_status = ck_info.get("status")

        with open(validate_root / "ck.csv", newline="") as handle:
            ck_rows = list(csv.reader(handle))
        if len(ck_rows) <= 1 and ck_status != "insufficient_states":
            raise PreflightError(
                "validate ck.csv has no data rows but criteria.ck.status is "
                "{!r}; expected 'insufficient_states'".format(ck_status)
            )

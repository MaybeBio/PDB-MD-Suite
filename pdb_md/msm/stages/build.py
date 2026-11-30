"""``build`` stage: estimate a validated microstate MSM and its ITS curve.

The stage turns ``cluster/dtrajs.npy`` into a microstate MSM at
``msm.lag_ns``.  Microstates that fall outside the largest connected set are
handled according to ``msm.connectivity``:

* ``"largest"`` (default) -- trim to the largest connected set, remap the
  trajectories and centers, and record the dropped states in ``meta.json``.
* ``"error"`` -- raise :class:`~pdb_md.msm.errors.PreflightError` naming the
  dropped states; never trim silently.

Artifacts
---------
``msm/counts.npy``, ``msm/tpm.npy``, ``msm/eigenvalues.npy``,
``msm/its.csv``, ``msm/state_map.npy``, ``msm/centers.npy``,
``msm/meta.json``.

``its.csv`` has columns ``lag_frames,lag_ns,timescale_ns_1,...``.  The
implied-timescale grid is ``validate.lag_grid_ns``; deeptime's leading
(stationary, ``inf``) timescale is dropped and the remaining timescales are
converted from frames to nanoseconds with ``dt_ps_effective / 1000``.  Lags
whose MSM cannot be estimated stay as ``NaN`` rows.
"""

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

import numpy as np

from ..config import MsmRunConfig
from ..errors import PreflightError
from ..io import TimeMeta
from ..msmcore import trim_to_largest_connected
from ..state import file_fingerprint, hash_or_missing, sha256_parts


def _load_time_meta(path: Path) -> TimeMeta:
    return TimeMeta.from_dict(json.loads(Path(path).read_text()))


def _dropped_state_sizes(
    dtrajs: List[np.ndarray], dropped: List[int]
) -> List[str]:
    """Describe each dropped state with its number of assigned frames."""

    counts = {state: 0 for state in dropped}
    for dtraj in dtrajs:
        for state in dropped:
            counts[state] += int(np.count_nonzero(dtraj == state))
    return ["{} ({})".format(state, counts[state]) for state in dropped]


class BuildStage:
    """Estimate the microstate MSM and the implied-timescale curve."""

    key = "build"
    deps = ("cluster",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        msm_root = Path(root) / "msm"
        return [
            msm_root / "counts.npy",
            msm_root / "tpm.npy",
            msm_root / "eigenvalues.npy",
            msm_root / "its.csv",
            msm_root / "state_map.npy",
            msm_root / "centers.npy",
            msm_root / "meta.json",
        ]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        cluster_root = Path(root) / "cluster"
        parts = [
            sha256_parts(
                [
                    asdict(cfg.msm),
                    [float(lag) for lag in cfg.validate.lag_grid_ns],
                ]
            )
        ]
        for name in ("dtrajs.npy", "centers.npy", "meta.json"):
            parts.append(
                hash_or_missing(cluster_root / name, root, hash_fn=file_fingerprint)
            )
        parts.append(
            hash_or_missing(
                Path(root) / "features" / "time_meta.json", root
            )
        )
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)

        dtrajs = [
            np.asarray(dtraj, dtype=np.intp)
            for dtraj in np.load(
                root / "cluster" / "dtrajs.npy", allow_pickle=True
            )
        ]
        centers = np.load(root / "cluster" / "centers.npy")
        time_meta = _load_time_meta(root / "features" / "time_meta.json")

        n_states_full = int(centers.shape[0])
        if n_states_full < 1:
            raise PreflightError("cluster centers are empty; cannot build an MSM")

        remapped, state_map = trim_to_largest_connected(dtrajs, n_states_full)
        dropped = sorted(
            int(state) for state in set(range(n_states_full)) - set(state_map.tolist())
        )

        if cfg.msm.connectivity == "error" and dropped:
            raise PreflightError(
                "msm.connectivity is 'error' but the lag-1 transition graph is "
                "disconnected; dropped state indices (frame counts): {}".format(
                    ", ".join(_dropped_state_sizes(dtrajs, dropped))
                )
            )

        if not remapped:
            raise PreflightError(
                "no trajectory frames remain after connectivity trimming "
                "(dropped states: {})".format(dropped)
            )

        # A fully connected chain yields the identity map; trimming yields the
        # sorted surviving states only.  ``centers[state_map]`` covers both.
        if state_map.size == n_states_full:
            state_map = np.arange(n_states_full, dtype=np.intp)
        trimmed_centers = np.asarray(centers)[state_map]

        lag_frames = time_meta.lag_frames(cfg.msm.lag_ns)
        model = ctx.backend.msm(
            remapped, lag_frames, bool(cfg.msm.reversible)
        )

        # An engine may trim disconnected microstates internally (PyEMMA's
        # default connectivity, MSMBuilder's ergodic cutoff, ...).  The MSM
        # dimension must match the state map, otherwise ``state_map.npy`` and
        # ``centers.npy`` would not line up with ``tpm.npy``.
        if int(np.asarray(model.tpm).shape[0]) != int(state_map.size):
            raise PreflightError(
                "backend returned an MSM with {} states but {} connected "
                "states were expected; engine-side trimming removed "
                "microstates. Re-cluster with a larger n_microstates or use a "
                "longer lag.".format(
                    int(np.asarray(model.tpm).shape[0]), int(state_map.size)
                )
            )

        msm_root = root / "msm"
        msm_root.mkdir(parents=True, exist_ok=True)
        np.save(msm_root / "counts.npy", np.asarray(model.counts, dtype=float))
        np.save(msm_root / "tpm.npy", np.asarray(model.tpm, dtype=float))
        np.save(
            msm_root / "eigenvalues.npy",
            np.real(np.asarray(model.eigenvalues, dtype=float)),
        )
        np.save(msm_root / "state_map.npy", state_map)
        np.save(msm_root / "centers.npy", trimmed_centers)

        lag_ns_grid = [float(lag) for lag in cfg.validate.lag_grid_ns]
        lag_frames_grid = [time_meta.lag_frames(lag) for lag in lag_ns_grid]
        n_eigs = int(state_map.size)
        if lag_frames_grid:
            raw_its = np.asarray(
                ctx.backend.its(remapped, lag_frames_grid, n_eigs), dtype=float
            )
        else:
            raw_its = np.zeros((0, n_eigs), dtype=float)
        # Column 0 is deeptime's stationary timescale (inf); drop it.
        timescales_ns = raw_its[:, 1:] * (
            float(time_meta.dt_ps_effective) / 1000.0
        )
        header = ["lag_frames", "lag_ns"] + [
            "timescale_ns_{}".format(index + 1)
            for index in range(timescales_ns.shape[1])
        ]
        with open(msm_root / "its.csv", "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for row, lag_frames_value in enumerate(lag_frames_grid):
                writer.writerow(
                    [int(lag_frames_value), lag_ns_grid[row]]
                    + [float(value) for value in timescales_ns[row]]
                )

        meta = {
            "lag_frames": int(lag_frames),
            "lag_ns": float(cfg.msm.lag_ns),
            "dt_ps_effective": float(time_meta.dt_ps_effective),
            "n_states_full": int(n_states_full),
            "n_states_connected": int(state_map.size),
            "dropped_states": [int(state) for state in dropped],
            "connectivity": cfg.msm.connectivity,
            "backend": getattr(ctx.backend, "name", None),
            "backend_version": getattr(ctx.backend, "version", None),
        }
        (msm_root / "meta.json").write_text(
            json.dumps(meta, indent=2) + "\n"
        )

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        msm_root = Path(root) / "msm"
        for name in (
            "counts.npy",
            "tpm.npy",
            "eigenvalues.npy",
            "its.csv",
            "state_map.npy",
            "centers.npy",
            "meta.json",
        ):
            if not (msm_root / name).is_file():
                raise PreflightError(
                    "build artifact missing: {}".format(msm_root / name)
                )

        tpm = np.load(msm_root / "tpm.npy")
        counts = np.load(msm_root / "counts.npy")
        if tpm.ndim != 2 or tpm.shape[0] != tpm.shape[1]:
            raise PreflightError(
                "msm tpm is not square (shape {})".format(tpm.shape)
            )
        if counts.shape != tpm.shape:
            raise PreflightError(
                "msm counts shape {} does not match tpm shape {}".format(
                    counts.shape, tpm.shape
                )
            )
        if not np.allclose(tpm.sum(axis=1), 1.0, atol=1e-6):
            raise PreflightError("msm tpm rows do not sum to 1")

        state_map = np.load(msm_root / "state_map.npy")
        centers = np.load(msm_root / "centers.npy")
        if state_map.ndim != 1:
            raise PreflightError("msm state_map is not 1-D")
        if int(centers.shape[0]) != int(state_map.shape[0]):
            raise PreflightError(
                "msm centers rows ({}) do not match state_map length ({})".format(
                    centers.shape[0], state_map.shape[0]
                )
            )

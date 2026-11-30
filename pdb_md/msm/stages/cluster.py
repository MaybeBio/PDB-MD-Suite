"""``cluster`` stage: discretize the tICA projection into microstates.

The stage reads ``tica/projection.npy``, asks the backend to cluster it, and
splits the resulting labels back into one discrete trajectory per input
trajectory (again using ``time_meta.frames_per_traj``).

``cluster/dtrajs.npy`` is an object array so the ragged trajectories stay
readable with ``np.load(..., allow_pickle=True)``.
"""

import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

import numpy as np

from ..config import MsmRunConfig
from ..errors import PreflightError
from ..io import TimeMeta
from ..state import file_fingerprint, hash_or_missing, sha256_parts


def _load_time_meta(path: Path) -> TimeMeta:
    return TimeMeta.from_dict(json.loads(Path(path).read_text()))


class ClusterStage:
    """Cluster the tICA projection into ``cluster.n_microstates`` states."""

    key = "cluster"
    deps = ("tica",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        cluster_root = Path(root) / "cluster"
        return [
            cluster_root / "dtrajs.npy",
            cluster_root / "centers.npy",
            cluster_root / "meta.json",
        ]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        tica_root = Path(root) / "tica"
        parts = [
            sha256_parts(
                [
                    asdict(cfg.cluster),
                    int(cfg.seed),
                ]
            )
        ]
        for name in ("projection.npy", "eigenvalues.npy", "meta.json"):
            parts.append(
                hash_or_missing(tica_root / name, root, hash_fn=file_fingerprint)
            )
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)

        projection = np.load(root / "tica" / "projection.npy")
        tica_meta = json.loads((root / "tica" / "meta.json").read_text())
        time_meta = _load_time_meta(root / "features" / "time_meta.json")

        labels, centers = ctx.backend.cluster(
            projection,
            cfg.cluster.method,
            int(cfg.cluster.n_microstates),
            int(cfg.seed),
        )
        labels = np.asarray(labels, dtype=np.intp)
        centers = np.asarray(centers, dtype=float)

        if int(labels.shape[0]) != int(sum(time_meta.frames_per_traj)):
            raise PreflightError(
                "cluster labels ({}) do not match time_meta frames ({})".format(
                    labels.shape[0], sum(time_meta.frames_per_traj)
                )
            )

        dtrajs = np.empty(len(time_meta.frames_per_traj), dtype=object)
        start = 0
        for index, count in enumerate(time_meta.frames_per_traj):
            stop = start + int(count)
            dtrajs[index] = labels[start:stop]
            start = stop

        cluster_root = root / "cluster"
        cluster_root.mkdir(parents=True, exist_ok=True)
        np.save(cluster_root / "dtrajs.npy", dtrajs, allow_pickle=True)
        np.save(cluster_root / "centers.npy", centers)
        meta = {
            "method": cfg.cluster.method,
            "n_microstates": int(cfg.cluster.n_microstates),
            "n_centers": int(centers.shape[0]),
            "seed": int(cfg.seed),
            "lag_frames": int(tica_meta["lag_frames"]),
            "dim": int(tica_meta["dim"]),
            "backend": getattr(ctx.backend, "name", None),
            "backend_version": getattr(ctx.backend, "version", None),
        }
        (cluster_root / "meta.json").write_text(
            json.dumps(meta, indent=2) + "\n"
        )

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        cluster_root = Path(root) / "cluster"
        for name in ("dtrajs.npy", "centers.npy", "meta.json"):
            if not (cluster_root / name).is_file():
                raise PreflightError(
                    "cluster artifact missing: {}".format(cluster_root / name)
                )

        dtrajs = np.load(cluster_root / "dtrajs.npy", allow_pickle=True)
        time_meta = _load_time_meta(Path(root) / "features" / "time_meta.json")

        if dtrajs.ndim != 1 or int(dtrajs.shape[0]) != len(
            time_meta.frames_per_traj
        ):
            raise PreflightError(
                "cluster dtrajs length ({}) does not match {} trajectories".format(
                    dtrajs.shape[0], len(time_meta.frames_per_traj)
                )
            )

        total = 0
        for index, count in enumerate(time_meta.frames_per_traj):
            dtraj = np.asarray(dtrajs[index])
            if dtraj.ndim != 1:
                raise PreflightError(
                    "cluster dtraj {} is not 1-D (shape {})".format(
                        index, dtraj.shape
                    )
                )
            if dtraj.dtype.kind != "i":
                raise PreflightError(
                    "cluster dtraj {} has non-integer dtype {}".format(
                        index, dtraj.dtype
                    )
                )
            if int(dtraj.shape[0]) != int(count):
                raise PreflightError(
                    "cluster dtraj {} has {} frames, expected {}".format(
                        index, dtraj.shape[0], count
                    )
                )
            total += int(dtraj.shape[0])

        projection = np.load(Path(root) / "tica" / "projection.npy")
        if total != int(projection.shape[0]):
            raise PreflightError(
                "cluster labels total {} but the tICA projection has {} rows".format(
                    total, projection.shape[0]
                )
            )

        centers = np.load(cluster_root / "centers.npy")
        if centers.ndim != 2:
            raise PreflightError(
                "cluster centers are not 2-D (shape {})".format(centers.shape)
            )
        if int(centers.shape[1]) != int(projection.shape[1]):
            raise PreflightError(
                "cluster centers have {} columns but the projection has {}".format(
                    centers.shape[1], projection.shape[1]
                )
            )
        if int(centers.shape[0]) != int(cfg.cluster.n_microstates):
            raise PreflightError(
                "cluster centers rows ({}) do not match n_microstates ({})".format(
                    centers.shape[0], cfg.cluster.n_microstates
                )
            )

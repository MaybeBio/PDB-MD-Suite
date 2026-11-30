"""``tica`` stage: dimensionality reduction of the feature matrices.

The stage loads the per-block arrays written by ``featurize``, concatenates
their columns in manifest order, splits the rows back into one array per
trajectory using ``time_meta.frames_per_traj``, and asks the configured
backend for a ``(n_frames, dim)`` tICA projection.

If the backend exposes the optional ``tica_diagnostics`` method, its
``singular_values`` are written to ``tica/eigenvalues.npy``; otherwise an empty
array is written, so downstream stages always find the artifact.
"""

import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np

from ..config import MsmRunConfig
from ..errors import PreflightError
from ..features import FeatureManifest
from ..io import TimeMeta
from ..state import file_fingerprint, hash_or_missing, sha256_parts


def load_time_meta(path: Path) -> TimeMeta:
    """Read a :class:`TimeMeta` from its JSON artifact."""

    return TimeMeta.from_dict(json.loads(Path(path).read_text()))


def load_feature_matrix(
    cfg: MsmRunConfig, root: Path
) -> Tuple[np.ndarray, FeatureManifest]:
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
        matrix = np.concatenate(columns, axis=1)
    else:  # pragma: no cover - config validation requires a feature block
        matrix = np.zeros((0, 0), dtype=np.float32)
    return matrix, manifest


def split_by_trajectory(
    matrix: np.ndarray, frames_per_traj: Tuple[int, ...]
) -> List[np.ndarray]:
    """Split the concatenated rows into one array per trajectory."""

    pieces: List[np.ndarray] = []
    start = 0
    for count in frames_per_traj:
        stop = start + int(count)
        pieces.append(matrix[start:stop])
        start = stop
    if start != int(matrix.shape[0]):
        raise PreflightError(
            "feature rows ({}) do not match time_meta frames ({})".format(
                matrix.shape[0], start
            )
        )
    return pieces


class TicaStage:
    """Project the concatenated features onto their leading tICA components."""

    key = "tica"
    deps = ("featurize",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        tica_root = Path(root) / "tica"
        return [
            tica_root / "projection.npy",
            tica_root / "eigenvalues.npy",
            tica_root / "meta.json",
        ]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        features_root = Path(root) / "features"
        parts = [sha256_parts([asdict(cfg.decomposition)])]
        for name in ("manifest.json", "time_meta.json"):
            parts.append(hash_or_missing(features_root / name, root))
        for path in sorted(features_root.glob("*.npy")):
            parts.append(hash_or_missing(path, root, hash_fn=file_fingerprint))
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)

        matrix, _manifest = load_feature_matrix(cfg, root)
        time_meta = load_time_meta(root / "features" / "time_meta.json")
        features = split_by_trajectory(matrix, time_meta.frames_per_traj)

        lag_frames = time_meta.lag_frames(cfg.decomposition.lag_ns)
        dim = int(cfg.decomposition.dim)
        projection = np.asarray(
            ctx.backend.tica(features, lag_frames, dim), dtype=float
        )

        diagnostics_fn = getattr(ctx.backend, "tica_diagnostics", None)
        diagnostics = {}
        if callable(diagnostics_fn):
            diagnostics = diagnostics_fn(features, lag_frames, dim) or {}
        eigenvalues = np.asarray(
            diagnostics.get("singular_values", np.array([], dtype=float)),
            dtype=float,
        )

        tica_root = root / "tica"
        tica_root.mkdir(parents=True, exist_ok=True)
        np.save(tica_root / "projection.npy", projection)
        np.save(tica_root / "eigenvalues.npy", eigenvalues)
        meta = {
            "method": cfg.decomposition.method,
            "dim": dim,
            "lag_frames": lag_frames,
            "lag_ns": float(cfg.decomposition.lag_ns),
            "n_frames": int(matrix.shape[0]),
            "n_features": int(matrix.shape[1]),
            "backend": getattr(ctx.backend, "name", None),
            "backend_version": getattr(ctx.backend, "version", None),
        }
        (tica_root / "meta.json").write_text(
            json.dumps(meta, indent=2) + "\n"
        )

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        tica_root = Path(root) / "tica"
        for name in ("projection.npy", "eigenvalues.npy", "meta.json"):
            if not (tica_root / name).is_file():
                raise PreflightError(
                    "tica artifact missing: {}".format(tica_root / name)
                )

        projection = np.load(tica_root / "projection.npy")
        if projection.ndim != 2:
            raise PreflightError(
                "tica projection is not 2-D (shape {})".format(projection.shape)
            )
        dim = int(cfg.decomposition.dim)
        if int(projection.shape[1]) != dim:
            raise PreflightError(
                "tica projection has {} columns but decomposition.dim is {}".format(
                    projection.shape[1], dim
                )
            )

        time_meta = load_time_meta(Path(root) / "features" / "time_meta.json")
        total_frames = int(sum(time_meta.frames_per_traj))
        if int(projection.shape[0]) != total_frames:
            raise PreflightError(
                "tica projection has {} rows but time_meta implies {}".format(
                    projection.shape[0], total_frames
                )
            )

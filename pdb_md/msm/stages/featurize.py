"""``featurize`` stage: stream trajectories into per-block feature matrices.

The stage resolves the feature blocks once against the topology, derives the
time metadata (frame spacing, trimming, striding), then streams every
trajectory chunk-by-chunk.  Each block is computed per chunk and concatenated,
first within a trajectory and then across trajectories, so memory stays bounded
by ``_CHUNK_FRAMES``.

Artifacts written below ``<root>/features``:

* ``<block>.npy``     - one ``float32`` ``(n_frames, n_features)`` matrix per block
* ``manifest.json``   - column offsets for the concatenated matrix
* ``time_meta.json``  - the :class:`~pdb_md.msm.io.TimeMeta` used
"""

import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

import numpy as np

from ..config import MsmRunConfig
from ..errors import PreflightError
from ..features import (
    FeatureManifest,
    build_feature_blocks,
    compute_block,
    manifest_entry,
)
from ..io import (
    TimeMeta,
    _require_mdtraj,
    build_time_meta,
    check_topology_matches,
    load_first_frame,
    load_topology,
    resolve_trajectories,
)
from ..state import file_fingerprint, hash_or_missing, sha256_parts

#: Frames per chunk when computing features.
_CHUNK_FRAMES = 100


def _resolve_paths_tolerant(cfg: MsmRunConfig, root: Path) -> List[Path]:
    """Resolve trajectory globs without requiring any match.

    ``input_hash`` must be computable during a first ``--dry-run``, before the
    input files exist, so it cannot use :func:`resolve_trajectories` (which
    raises on an unmatched pattern).  Anything actually present is included;
    the patterns themselves are hashed separately through ``cfg.input``.
    """

    base = Path(root)
    matches = set()
    for pattern in cfg.input.trajectories:
        candidate = Path(pattern)
        if candidate.is_absolute():
            found = sorted(candidate.parent.glob(candidate.name))
        else:
            found = sorted(base.glob(pattern))
        matches.update(found)
    return sorted(matches)


class FeaturizeStage:
    """Compute every configured feature block over every trajectory."""

    key = "featurize"
    deps = ()

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        # Accepted so the class can be used directly as a StageFactory; the
        # authoritative configuration is still ``ctx.cfg`` at run time.
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        features_root = Path(root) / "features"
        paths = [
            features_root / "manifest.json",
            features_root / "time_meta.json",
        ]
        paths.extend(
            features_root / "{}.npy".format(block.name) for block in cfg.features
        )
        return paths

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        parts = [
            sha256_parts(
                [asdict(cfg.input), [asdict(block) for block in cfg.features]]
            ),
            hash_or_missing(cfg.input.topology, root),
        ]
        for path in _resolve_paths_tolerant(cfg, root):
            parts.append(hash_or_missing(path, root, hash_fn=file_fingerprint))
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)
        mdtraj = _require_mdtraj()

        top = load_topology(cfg.input.topology)
        paths = resolve_trajectories(cfg.input, root)
        first_frame = load_first_frame(paths, top)
        # Reject a structure/trajectory atom-order mismatch before writing any
        # block: a mismatch silently mislabels every distance feature.
        check_topology_matches(top, first_frame)
        reference = None
        if any(block.kind == "rmsd" for block in cfg.features):
            reference = first_frame

        blocks = build_feature_blocks(cfg, top, reference=reference)
        time_meta = build_time_meta(cfg.input, root, top)

        per_block: List[List[np.ndarray]] = [[] for _ in blocks]
        stride = max(int(cfg.input.stride), 1)

        for index, path in enumerate(paths):
            take = int(time_meta.frames_per_traj[index])
            if take <= 0:
                continue
            if cfg.input.start_ns is None:
                skip = 0
            else:
                start_frame = int(
                    round(cfg.input.start_ns * 1000.0 / time_meta.dt_ps)
                )
                # ``iterload``'s stride grid is anchored at frame 0, while
                # ``TimeMeta`` trims by raw frame first.  Flooring the start
                # onto the stride grid and then taking exactly
                # ``frames_per_traj[index]`` frames guarantees the row count
                # agrees with ``TimeMeta`` (at most one boundary frame early
                # when start_ns is not a multiple of the stride).
                skip = max(start_frame, 0) // stride

            seen = 0
            collected: List[List[np.ndarray]] = [[] for _ in blocks]
            for chunk in mdtraj.iterload(
                str(path), top=top, stride=stride, chunk=_CHUNK_FRAMES
            ):
                n_frames = int(chunk.n_frames)
                lo = max(0, skip - seen)
                hi = min(n_frames, skip + take - seen)
                seen += n_frames
                if hi <= lo:
                    continue
                sliced = chunk[lo:hi]
                for block_index, block in enumerate(blocks):
                    collected[block_index].append(compute_block(block, sliced))

            for block_index in range(len(blocks)):
                if collected[block_index]:
                    per_block[block_index].append(
                        np.vstack(collected[block_index])
                    )

        features_root = root / "features"
        features_root.mkdir(parents=True, exist_ok=True)

        manifest_blocks = []
        offset = 0
        for block, pieces in zip(blocks, per_block):
            if pieces:
                data = np.vstack(pieces)
            else:
                data = np.zeros((0, 0), dtype=np.float32)
            data = np.ascontiguousarray(data, dtype=np.float32)
            n_features = int(data.shape[1])
            np.save(features_root / "{}.npy".format(block.name), data)
            manifest_blocks.append(
                manifest_entry(
                    block,
                    start=offset,
                    stop=offset + n_features,
                    n_features=n_features,
                )
            )
            offset += n_features

        FeatureManifest(blocks=manifest_blocks, n_features=offset).save(
            features_root / "manifest.json"
        )
        (features_root / "time_meta.json").write_text(
            json.dumps(time_meta.to_dict(), indent=2) + "\n"
        )

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        features_root = Path(root) / "features"
        manifest_path = features_root / "manifest.json"
        time_meta_path = features_root / "time_meta.json"

        if not manifest_path.is_file():
            raise PreflightError("featurize produced no manifest: {}".format(manifest_path))
        if not time_meta_path.is_file():
            raise PreflightError(
                "featurize produced no time metadata: {}".format(time_meta_path)
            )

        manifest = FeatureManifest.load(manifest_path)
        time_meta = TimeMeta.from_dict(json.loads(time_meta_path.read_text()))
        total_frames = int(sum(time_meta.frames_per_traj))

        total_features = 0
        for entry in manifest.blocks:
            path = features_root / "{}.npy".format(entry["name"])
            if not path.is_file():
                raise PreflightError("featurize artifact missing: {}".format(path))
            data = np.load(path)
            if data.ndim != 2:
                raise PreflightError(
                    "feature block {!r} is not 2-D (shape {})".format(
                        entry["name"], data.shape
                    )
                )
            if int(data.shape[0]) != total_frames:
                raise PreflightError(
                    "feature block {!r} has {} rows but time_meta implies {}".format(
                        entry["name"], data.shape[0], total_frames
                    )
                )
            if int(data.shape[1]) != int(entry["n_features"]):
                raise PreflightError(
                    "feature block {!r} has {} columns but the manifest says "
                    "{}".format(
                        entry["name"], data.shape[1], entry["n_features"]
                    )
                )
            total_features += int(data.shape[1])

        if total_features != int(manifest.n_features):
            raise PreflightError(
                "feature blocks total {} columns but the manifest says {}".format(
                    total_features, manifest.n_features
                )
            )

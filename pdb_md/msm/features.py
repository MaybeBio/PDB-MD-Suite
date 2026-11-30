"""Feature blocks for the MSM ``featurize`` stage.

A :class:`FeatureBlock` is a declarative recipe: selections are resolved to
atom indices once (against a topology), and :func:`compute_block` turns the
block plus a trajectory into a ``float32`` array of shape
``(n_frames, n_features)``.

Units: mdtraj reports distances and RMSD in nanometers; both are converted to
Angstroms (``x 10``) so the MSM input matches the rest of this toolkit.
Dihedral values stay in radians (mdtraj's native unit).

Three pair modes are supported for distance/contact blocks:

``all``
    Expand every selection pair into its full cartesian product of atom pairs.
``min``
    Emit one feature per selection pair: the minimum distance between the two
    atom groups in each frame.  The atom groups live in
    ``block.meta["group_pairs"]``.
``explicit``
    Take the ``pairs`` entries literally as atom-index pairs (or as selection
    names that each resolve to exactly one atom).

``mdtraj`` is imported lazily so importing this module never requires the
optional ``msm`` extra.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .config import FeatureBlockConfig, MsmRunConfig
from .errors import ConfigError, PreflightError

try:  # optional dependency; imported lazily in spirit via this guarded import
    import mdtraj as _md
except ImportError:  # pragma: no cover - exercised only without the msm extra
    _md = None


#: mdtraj distances are in nanometers; MSM features are reported in Angstroms.
_NM_TO_ANGSTROM = 10.0

#: Rows of the frame-by-group-pair distance cube computed per chunk in ``min``
#: mode, to bound peak memory for large atom groups.
_MIN_MODE_FRAME_CHUNK = 256

#: Upper bound on ``len(A) * len(B)`` for one ``mode: min`` selection pair.
#: Larger groups would still materialize an (n_frames, |A|, |B|) cube per
#: chunk, so reject them with a suggestion to shrink the selections/stride.
_MIN_MODE_MAX_ATOM_PAIRS = 1_000_000

#: Metadata keys copied into the serialized feature manifest.  Only plain,
#: bounded/bounded-by-hash values live here, never the full atom-pair list of
#: an ``all`` block (that can reach ``max_pairs`` entries).
_MANIFEST_META_KEYS = (
    "selections",
    "selection",
    "mode",
    "pairs",
    "pairs_hash",
    "pairs_count",
    "group_pairs",
    "cutoff_nm",
    "scheme",
    "reference",
    "residue_pairs",
    "type",
)


def _selection_records(block_cfg: FeatureBlockConfig) -> List[Dict[str, str]]:
    """Return ``[{name, selection}, ...]`` for the manifest (audit trail)."""

    return [
        {"name": spec.name, "selection": spec.selection}
        for spec in block_cfg.selections
    ]


def _pairs_hash(pairs: Sequence[Any]) -> str:
    """Stable sha256 of the sorted ``(i, j)`` atom-index list."""

    payload = json.dumps(
        sorted((int(pair.i), int(pair.j)) for pair in pairs),
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AtomPair:
    """One distance feature: atoms ``i`` and ``j`` with a human label."""

    i: int
    j: int
    label: str


@dataclass
class FeatureBlock:
    """A resolved feature block, ready for :func:`compute_block`.

    ``pairs`` identifies distance features.  ``meta`` carries everything the
    computation needs beyond the pair indices (mode, selections' atom groups,
    contact scheme/cutoff, dihedral type, RMSD reference, ...).
    """

    name: str
    kind: str
    pairs: Tuple[AtomPair, ...] = ()
    meta: Dict[str, Any] = field(default_factory=dict)


def _require_mdtraj():
    if _md is None:
        raise PreflightError(
            "mdtraj is required to build and compute MSM feature blocks",
            hint="pip install 'pdb-md[msm]'",
        )
    return _md


# ---------------------------------------------------------------------------
# Selection resolution
# ---------------------------------------------------------------------------


def _selection_indices(topology: Any, selection: str, block_name: str) -> np.ndarray:
    """Resolve an mdtraj selection string to a non-empty atom-index array."""

    try:
        indices = topology.select(selection)
    except Exception as exc:  # mdtraj raises ValueError for bad DSL
        raise ConfigError(
            "feature block {!r}: invalid selection {!r}: {}".format(
                block_name, selection, exc
            )
        )
    indices = np.asarray(indices, dtype=int)
    if indices.size == 0:
        raise ConfigError(
            "feature block {!r}: selection {!r} selected no atoms".format(
                block_name, selection
            )
        )
    return indices


def _resolve_selections(
    topology: Any, block_cfg: FeatureBlockConfig
) -> Dict[str, np.ndarray]:
    resolved: Dict[str, np.ndarray] = {}
    for spec in block_cfg.selections:
        resolved[spec.name] = _selection_indices(
            topology, spec.selection, block_cfg.name
        )
    return resolved


def _selection_pairs(
    block_cfg: FeatureBlockConfig, resolved: Dict[str, np.ndarray]
) -> List[Tuple[str, str]]:
    """Return validated ``(selection_name_a, selection_name_b)`` pairs."""

    if not block_cfg.pairs:
        raise ConfigError(
            "feature block {!r} (kind {!r}) requires at least one entry under "
            "'pairs': [[selection_a, selection_b], ...]".format(
                block_cfg.name, block_cfg.kind
            )
        )

    pairs: List[Tuple[str, str]] = []
    for index, raw in enumerate(block_cfg.pairs, 1):
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise ConfigError(
                "feature block {!r}: pairs[{}] must be a two-element list "
                "[selection_a, selection_b]".format(block_cfg.name, index)
            )
        name_a, name_b = raw
        for name in (name_a, name_b):
            if name not in resolved:
                raise ConfigError(
                    "feature block {!r}: pairs[{}] references unknown selection "
                    "{!r} (known: {})".format(
                        block_cfg.name,
                        index,
                        name,
                        ", ".join(sorted(resolved)) or "<none>",
                    )
                )
        pairs.append((name_a, name_b))
    return pairs


def _guard_max_pairs(
    block_name: str,
    n_pairs: int,
    max_pairs: int,
    suggestion: str = "reduce the selections or use mode: min",
) -> None:
    if n_pairs > max_pairs:
        raise ConfigError(
            "feature block {!r}: expanded to {} pairs, above max_pairs={}; "
            "{}".format(block_name, n_pairs, max_pairs, suggestion)
        )


# ---------------------------------------------------------------------------
# Block builders (one per kind)
# ---------------------------------------------------------------------------


def _build_explicit_pairs(
    block_cfg: FeatureBlockConfig,
    topology: Any,
    resolved: Dict[str, np.ndarray],
) -> List[AtomPair]:
    """Interpret ``pairs`` literally as atom-index (or single-atom) endpoints."""

    def endpoint(raw: Any, index: int, side: int) -> int:
        if isinstance(raw, (int, np.integer)):
            atom = int(raw)
        elif isinstance(raw, str) and raw in resolved:
            atoms = resolved[raw]
            if atoms.size != 1:
                raise ConfigError(
                    "feature block {!r}: explicit pairs[{}][{}] selection {!r} "
                    "resolves to {} atoms; explicit mode needs exactly one atom "
                    "per endpoint".format(
                        block_cfg.name, index, side, raw, atoms.size
                    )
                )
            return int(atoms[0])
        else:
            raise ConfigError(
                "feature block {!r}: explicit pairs[{}][{}] must be an atom "
                "index or a single-atom selection name (got {!r})".format(
                    block_cfg.name, index, side, raw
                )
            )
        if not 0 <= atom < int(topology.n_atoms):
            raise ConfigError(
                "feature block {!r}: explicit atom index {} is out of range "
                "for a {}-atom topology".format(
                    block_cfg.name, atom, int(topology.n_atoms)
                )
            )
        return atom

    if not block_cfg.pairs:
        raise ConfigError(
            "feature block {!r}: mode: explicit requires pairs to list "
            "atom-index pairs, e.g. [[0, 4], [1, 5]]".format(block_cfg.name)
        )

    pairs: List[AtomPair] = []
    for index, raw in enumerate(block_cfg.pairs, 1):
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise ConfigError(
                "feature block {!r}: explicit pairs[{}] must be a two-element "
                "list (got {!r})".format(block_cfg.name, index, raw)
            )
        i = endpoint(raw[0], index, 0)
        j = endpoint(raw[1], index, 1)
        pairs.append(AtomPair(i, j, "explicit:{}|{}".format(i, j)))
    return pairs


def _build_distances(
    block_cfg: FeatureBlockConfig,
    topology: Any,
    reference: Optional[Any],
) -> FeatureBlock:
    resolved = _resolve_selections(topology, block_cfg)
    mode = block_cfg.mode

    if mode == "explicit":
        _guard_max_pairs(block_cfg.name, len(block_cfg.pairs), block_cfg.max_pairs)
        pairs = _build_explicit_pairs(block_cfg, topology, resolved)
        return FeatureBlock(
            block_cfg.name,
            "distances",
            tuple(pairs),
            {
                "mode": "explicit",
                "selections": _selection_records(block_cfg),
                "pairs": [[int(pair.i), int(pair.j)] for pair in pairs],
                "pairs_count": len(pairs),
                "pairs_hash": _pairs_hash(pairs),
            },
        )

    if mode not in ("all", "min"):
        raise ConfigError(
            "feature block {!r}: kind 'distances' does not support mode {!r} "
            "(use all, min or explicit)".format(block_cfg.name, mode)
        )

    selection_pairs = _selection_pairs(block_cfg, resolved)
    # Guard on the expansion size before materializing any AtomPair: a large
    # selection (e.g. 5k x 5k) would otherwise allocate millions of objects
    # only to fail afterwards.
    if mode == "all":
        n_pairs = sum(
            int(resolved[name_a].size) * int(resolved[name_b].size)
            for name_a, name_b in selection_pairs
        )
    else:  # min
        n_pairs = len(selection_pairs)
    _guard_max_pairs(block_cfg.name, n_pairs, block_cfg.max_pairs)

    pairs: List[AtomPair] = []
    group_pairs: List[Tuple[Tuple[int, ...], Tuple[int, ...]]] = []

    for name_a, name_b in selection_pairs:
        atoms_a = resolved[name_a]
        atoms_b = resolved[name_b]
        if mode == "all":
            for i in atoms_a:
                for j in atoms_b:
                    pairs.append(
                        AtomPair(
                            int(i),
                            int(j),
                            "{}:{}|{}:{}".format(name_a, int(i), name_b, int(j)),
                        )
                    )
        else:  # min
            # A ``min`` distance across overlapping groups is dominated by the
            # i == j terms and collapses to a constant zero feature, so the two
            # selections must be disjoint.
            if np.intersect1d(atoms_a, atoms_b).size:
                raise ConfigError(
                    "feature block {!r}: mode: min requires disjoint selections "
                    "for each pair, but {!r} and {!r} share atoms; use two "
                    "non-overlapping selections (for example protein CA vs "
                    "nucleic C1')".format(block_cfg.name, name_a, name_b)
                )
            if int(atoms_a.size) * int(atoms_b.size) > _MIN_MODE_MAX_ATOM_PAIRS:
                raise ConfigError(
                    "feature block {!r}: mode: min pair ({!r}, {!r}) expands to "
                    "{} atom pairs, above {}; use smaller selections or a "
                    "larger input.stride".format(
                        block_cfg.name,
                        name_a,
                        name_b,
                        int(atoms_a.size) * int(atoms_b.size),
                        _MIN_MODE_MAX_ATOM_PAIRS,
                    )
                )
            tuple_a = tuple(int(x) for x in atoms_a)
            tuple_b = tuple(int(x) for x in atoms_b)
            group_pairs.append((tuple_a, tuple_b))
            pairs.append(AtomPair(-1, -1, "min({},{})".format(name_a, name_b)))

    meta: Dict[str, Any] = {
        "mode": mode,
        "selections": _selection_records(block_cfg),
        "pairs_count": len(pairs),
    }
    if mode == "min":
        meta["group_pairs"] = tuple(group_pairs)
    else:  # all: keep the manifest bounded with a hash + count only
        meta["pairs_hash"] = _pairs_hash(pairs)
    return FeatureBlock(block_cfg.name, "distances", tuple(pairs), meta)


def _residue_pairs_from_groups(
    topology: Any,
    group_pairs: Sequence[Tuple[Sequence[int], Sequence[int]]],
    max_pairs: Optional[int] = None,
    block_name: str = "",
    suggestion: str = "narrow the selections or raise max_pairs",
) -> List[Tuple[int, int]]:
    """Map atom groups to the unique, ordered residue pairs between them.

    Residue pairs where both selections fall in the same residue are skipped:
    they are internal coordinates with no inter-residue meaning.  When
    ``max_pairs`` is given, the guard fires as soon as the next unique pair
    would exceed it, so an oversized expansion is never materialized.
    """

    residue_pairs: List[Tuple[int, int]] = []
    seen = set()
    for atoms_a, atoms_b in group_pairs:
        residues_a = sorted({int(topology.atom(i).residue.index) for i in atoms_a})
        residues_b = sorted({int(topology.atom(j).residue.index) for j in atoms_b})
        for residue_a in residues_a:
            for residue_b in residues_b:
                if residue_a == residue_b:
                    continue
                key = (residue_a, residue_b)
                if key not in seen:
                    if max_pairs is not None:
                        _guard_max_pairs(
                            block_name, len(residue_pairs) + 1, max_pairs, suggestion
                        )
                    seen.add(key)
                    residue_pairs.append(key)
    return residue_pairs


def _build_contacts(
    block_cfg: FeatureBlockConfig,
    topology: Any,
    reference: Optional[Any],
) -> FeatureBlock:
    if block_cfg.cutoff_nm is None:
        raise ConfigError(
            "feature block {!r}: kind 'contacts' requires cutoff_nm (e.g. 0.5)".format(
                block_cfg.name
            )
        )
    if not block_cfg.cutoff_nm > 0:
        raise ConfigError(
            "feature block {!r}: cutoff_nm must be positive (got {})".format(
                block_cfg.name, block_cfg.cutoff_nm
            )
        )

    resolved = _resolve_selections(topology, block_cfg)
    selection_pairs = _selection_pairs(block_cfg, resolved)

    pairs: List[AtomPair] = []
    group_pairs: List[Tuple[Tuple[int, ...], Tuple[int, ...]]] = []
    for name_a, name_b in selection_pairs:
        group_pairs.append(
            (
                tuple(int(x) for x in resolved[name_a]),
                tuple(int(x) for x in resolved[name_b]),
            )
        )
        pairs.append(
            AtomPair(-1, -1, "contact({},{})".format(name_a, name_b))
        )

    residue_pairs = _residue_pairs_from_groups(
        topology,
        group_pairs,
        max_pairs=block_cfg.max_pairs,
        block_name=block_cfg.name,
        suggestion="narrow the selections or raise max_pairs",
    )

    # ``residue_pairs`` is intentionally *absent* here: the first call to
    # ``compute_block`` selects the columns and stores them, and every later
    # call (subsequent chunks or trajectories) reuses that fixed set.  Setting
    # it to ``[]`` would instead lock the block to zero columns.
    meta: Dict[str, Any] = {
        "mode": "contacts",
        "selections": _selection_records(block_cfg),
        "group_pairs": tuple(group_pairs),
        "scheme": block_cfg.scheme,
        "cutoff_nm": float(block_cfg.cutoff_nm),
    }
    return FeatureBlock(block_cfg.name, "contacts", tuple(pairs), meta)


def _build_dihedrals(
    block_cfg: FeatureBlockConfig,
    topology: Any,
    reference: Optional[Any],
) -> FeatureBlock:
    if block_cfg.type != "phi_psi":
        raise ConfigError(
            "feature block {!r}: kind 'dihedrals' requires type: phi_psi "
            "(got {!r})".format(block_cfg.name, block_cfg.type)
        )
    return FeatureBlock(
        block_cfg.name,
        "dihedrals",
        (),
        {"type": "phi_psi", "mode": "phi_psi", "selections": []},
    )


def _build_rmsd(
    block_cfg: FeatureBlockConfig,
    topology: Any,
    reference: Optional[Any],
) -> FeatureBlock:
    if reference is None:
        raise ConfigError(
            "feature block {!r}: kind 'rmsd' requires a reference trajectory "
            "(pass a one-frame mdtraj.Trajectory as reference=...)".format(
                block_cfg.name
            )
        )
    if not block_cfg.selection:
        raise ConfigError(
            "feature block {!r}: kind 'rmsd' requires a selection".format(
                block_cfg.name
            )
        )

    atom_indices = _selection_indices(topology, block_cfg.selection, block_cfg.name)
    reference_n_atoms = int(reference.n_atoms)
    if reference_n_atoms != int(topology.n_atoms):
        raise ConfigError(
            "feature block {!r}: reference has {} atoms but the topology has "
            "{}; RMSD needs matching atom orders".format(
                block_cfg.name, reference_n_atoms, int(topology.n_atoms)
            )
        )
    reference_xyz = np.asarray(reference.xyz[0], dtype=np.float64)

    meta: Dict[str, Any] = {
        "atom_indices": tuple(int(index) for index in atom_indices),
        "reference_xyz": reference_xyz,
        "reference": block_cfg.reference,
        "selection": block_cfg.selection,
        "selections": [
            {"name": "reference", "selection": block_cfg.selection}
        ],
    }
    return FeatureBlock(block_cfg.name, "rmsd", (), meta)


_BUILDERS = {
    "distances": _build_distances,
    "contacts": _build_contacts,
    "dihedrals": _build_dihedrals,
    "rmsd": _build_rmsd,
}


def build_feature_blocks(
    cfg: MsmRunConfig,
    top: Any,
    reference: Optional[Any] = None,
) -> List[FeatureBlock]:
    """Resolve every ``cfg.features`` entry into a :class:`FeatureBlock`.

    ``reference`` is a one-frame ``mdtraj.Trajectory`` used by ``kind: rmsd``
    blocks; any other block kind ignores it.  A missing reference for an RMSD
    block is a :class:`ConfigError`, as is an unknown selection, a malformed
    pair list, or an expansion above ``max_pairs``.
    """

    _require_mdtraj()

    blocks: List[FeatureBlock] = []
    for block_cfg in cfg.features:
        builder = _BUILDERS.get(block_cfg.kind)
        if builder is None:
            raise ConfigError(
                "feature block {!r}: unknown kind {!r} (expected one of {})".format(
                    block_cfg.name, block_cfg.kind, ", ".join(sorted(_BUILDERS))
                )
            )
        blocks.append(builder(block_cfg, top, reference))
    return blocks


# ---------------------------------------------------------------------------
# Computation
# ---------------------------------------------------------------------------


def _compute_distances(block: FeatureBlock, traj: Any, mdtraj: Any) -> np.ndarray:
    mode = block.meta.get("mode", "all")
    n_frames = int(traj.n_frames)

    if mode == "min":
        group_pairs = block.meta.get("group_pairs", ())
        if not group_pairs:
            return np.zeros((n_frames, 0), dtype=np.float32)
        columns = [
            _min_group_distance(traj.xyz, atoms_a, atoms_b)
            for atoms_a, atoms_b in group_pairs
        ]
        values = np.stack(columns, axis=1)
        return np.asarray(values, dtype=np.float32)

    indices = np.asarray(
        [[pair.i, pair.j] for pair in block.pairs], dtype=np.int32
    )
    if indices.size == 0:
        return np.zeros((n_frames, 0), dtype=np.float32)
    distances = mdtraj.compute_distances(traj, indices)
    return np.asarray(distances * _NM_TO_ANGSTROM, dtype=np.float32)


def _min_group_distance(
    xyz: np.ndarray, atoms_a: Sequence[int], atoms_b: Sequence[int]
) -> np.ndarray:
    """Per-frame minimum distance (Angstroms) between two atom groups."""

    group_a = np.asarray(atoms_a, dtype=int)
    group_b = np.asarray(atoms_b, dtype=int)
    n_frames = int(xyz.shape[0])
    result = np.empty(n_frames, dtype=np.float64)

    for start in range(0, n_frames, _MIN_MODE_FRAME_CHUNK):
        stop = min(start + _MIN_MODE_FRAME_CHUNK, n_frames)
        chunk_a = xyz[start:stop][:, group_a, :]
        chunk_b = xyz[start:stop][:, group_b, :]
        diff = chunk_a[:, :, None, :] - chunk_b[:, None, :, :]
        distances = np.linalg.norm(diff, axis=-1)
        result[start:stop] = distances.min(axis=(1, 2))
    return result * _NM_TO_ANGSTROM


def _compute_contacts(block: FeatureBlock, traj: Any, mdtraj: Any) -> np.ndarray:
    n_frames = int(traj.n_frames)
    fixed = block.meta.get("residue_pairs")

    if fixed is not None:
        # A fixed column set was selected by an earlier chunk/trajectory; reuse
        # it verbatim so every trajectory contributes the same columns.
        residue_pairs = [(int(a), int(b)) for a, b in fixed]
        if not residue_pairs:
            return np.zeros((n_frames, 0), dtype=np.float32)
        distances, _ = mdtraj.compute_contacts(
            traj,
            contacts=np.asarray(residue_pairs, dtype=np.int32),
            scheme=block.meta.get("scheme", "closest-heavy"),
            ignore_nonprotein=False,
        )
        return np.asarray(
            np.asarray(distances, dtype=np.float64) * _NM_TO_ANGSTROM,
            dtype=np.float32,
        )

    residue_pairs = _residue_pairs_from_groups(
        traj.topology, block.meta.get("group_pairs", ())
    )
    if not residue_pairs:
        block.meta["residue_pairs"] = []
        return np.zeros((n_frames, 0), dtype=np.float32)

    distances, used_pairs = mdtraj.compute_contacts(
        traj,
        contacts=np.asarray(residue_pairs, dtype=np.int32),
        scheme=block.meta.get("scheme", "closest-heavy"),
        ignore_nonprotein=False,
    )
    distances = np.asarray(distances, dtype=np.float64) * _NM_TO_ANGSTROM
    used_pairs = np.asarray(used_pairs, dtype=int)

    cutoff_angstrom = float(block.meta["cutoff_nm"]) * _NM_TO_ANGSTROM
    if n_frames:
        keep = distances.min(axis=0) < cutoff_angstrom
    else:  # pragma: no cover - trajectories always have at least one frame
        keep = np.zeros(distances.shape[1], dtype=bool)

    block.meta["residue_pairs"] = [
        (int(pair[0]), int(pair[1])) for pair in used_pairs[keep]
    ]
    return np.asarray(distances[:, keep], dtype=np.float32)


def _compute_dihedrals(block: FeatureBlock, traj: Any, mdtraj: Any) -> np.ndarray:
    if block.meta.get("type") != "phi_psi":
        raise ConfigError(
            "feature block {!r}: unsupported dihedral type {!r}".format(
                block.name, block.meta.get("type")
            )
        )
    phi_indices, phi_values = mdtraj.compute_phi(traj)
    psi_indices, psi_values = mdtraj.compute_psi(traj)
    block.meta["phi_indices"] = np.asarray(phi_indices, dtype=int)
    block.meta["psi_indices"] = np.asarray(psi_indices, dtype=int)

    parts = [part for part in (phi_values, psi_values) if np.asarray(part).size]
    if not parts:
        return np.zeros((int(traj.n_frames), 0), dtype=np.float32)
    return np.asarray(np.concatenate(parts, axis=1), dtype=np.float32)


def _compute_rmsd(block: FeatureBlock, traj: Any, mdtraj: Any) -> np.ndarray:
    atom_indices = np.asarray(block.meta["atom_indices"], dtype=int)
    reference_xyz = np.asarray(block.meta["reference_xyz"], dtype=np.float32)
    reference = mdtraj.Trajectory(
        xyz=reference_xyz[None, :, :], topology=traj.topology
    )
    values = mdtraj.rmsd(traj, reference, atom_indices=atom_indices)
    # mdtraj returns nm; every distance-like feature is reported in Angstroms.
    return np.asarray(
        np.asarray(values, dtype=np.float64) * _NM_TO_ANGSTROM, dtype=np.float32
    ).reshape(-1, 1)


_COMPUTERS = {
    "distances": _compute_distances,
    "contacts": _compute_contacts,
    "dihedrals": _compute_dihedrals,
    "rmsd": _compute_rmsd,
}


def compute_block(block: FeatureBlock, traj: Any) -> np.ndarray:
    """Compute ``block`` over ``traj`` as a ``(n_frames, n_features)`` array.

    The returned array is always ``float32``.  Distance and contact features
    are in Angstroms; dihedrals are in radians and RMSD in Angstroms.
    """

    mdtraj = _require_mdtraj()
    computer = _COMPUTERS.get(block.kind)
    if computer is None:
        raise ConfigError(
            "feature block {!r}: unknown kind {!r}".format(block.name, block.kind)
        )
    return computer(block, traj, mdtraj)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    """Recursively convert numpy scalars/arrays and tuples to JSON values."""

    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def manifest_entry(
    block: FeatureBlock, *, start: int, stop: int, n_features: int
) -> dict:
    """Build one manifest block entry, including the bounded audit metadata.

    ``all`` distance blocks record only ``pairs_hash`` + ``pairs_count`` so the
    manifest cannot grow to ``max_pairs`` entries; ``explicit`` blocks record
    their bounded pair list; ``min`` blocks record ``group_pairs``; contacts
    record ``cutoff_nm``/``scheme`` and the residue pairs chosen on the first
    compute; RMSD records its reference descriptor.
    """

    entry: Dict[str, Any] = {
        "name": block.name,
        "kind": block.kind,
        "start": int(start),
        "stop": int(stop),
        "n_features": int(n_features),
    }
    for key in _MANIFEST_META_KEYS:
        if key in block.meta:
            entry[key] = _jsonable(block.meta[key])
    entry.setdefault("mode", block.kind)
    if block.kind == "contacts":
        entry["pairs_count"] = len(block.meta.get("residue_pairs", []))
    elif block.kind == "rmsd":
        entry["pairs_count"] = 1
    else:
        entry.setdefault("pairs_count", int(n_features))
    return entry


@dataclass
class FeatureManifest:
    """JSON manifest describing the concatenated feature matrix.

    ``blocks`` holds one plain dict per block.  Every entry has ``name``,
    ``kind``, ``start``, ``stop`` and ``n_features`` (column offsets into the
    concatenated matrix) plus the audit metadata built by
    :func:`manifest_entry`: selection strings, ``mode``, ``pairs_count``, and
    then the bounded mode-specific detail (``pairs_hash`` for ``all``,
    concrete ``pairs`` for ``explicit``, ``group_pairs`` for ``min``,
    ``cutoff_nm``/``scheme``/``residue_pairs`` for contacts, ``reference`` for
    RMSD).  Numpy arrays from :attr:`FeatureBlock.meta` are never serialized.
    """

    blocks: List[dict]
    n_features: int

    def to_dict(self) -> dict:
        # Entries are assembled as plain JSON values by ``manifest_entry`` (or
        # supplied directly by tests), so pass them through unchanged instead
        # of stripping the audit metadata.
        return {
            "blocks": [dict(block) for block in self.blocks],
            "n_features": int(self.n_features),
        }

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2) + "\n")

    @classmethod
    def load(cls, path: Path) -> "FeatureManifest":
        raw = json.loads(Path(path).read_text())
        return cls(blocks=list(raw["blocks"]), n_features=int(raw["n_features"]))

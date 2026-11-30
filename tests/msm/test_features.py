"""Tests for ``pdb_md.msm.features``: feature blocks and their values.

``mdtraj`` is optional, so every fixture that needs it uses
``pytest.importorskip`` inside the fixture (never at module scope), matching
the rest of ``tests/msm``.
"""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from pdb_md.msm import features
from pdb_md.msm.config import FeatureBlockConfig, SelectionSpec, load_config
from pdb_md.msm.errors import ConfigError
from pdb_md.msm.features import (
    AtomPair,
    FeatureBlock,
    FeatureManifest,
    build_feature_blocks,
    compute_block,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def mdtraj():
    return pytest.importorskip("mdtraj")


def _cfg(*blocks):
    """A minimal stand-in exposing only ``features`` (all the builder reads)."""

    return SimpleNamespace(features=tuple(blocks))


def _dist_block(**overrides):
    """A 2 x 3 distance block over the five-atom toy topology."""

    values = dict(
        name="dna_protein",
        kind="distances",
        selections=(
            SelectionSpec("a", "name C1 C2"),
            SelectionSpec("b", "name C3 C4 C5"),
        ),
        pairs=(("a", "b"),),
        mode="all",
        max_pairs=50000,
    )
    values.update(overrides)
    return FeatureBlockConfig(**values)


def _distinct_traj(mdtraj, topology, n_frames=7):
    """A trajectory whose atoms sit at distinct positions (no global drift)."""

    rng = np.random.RandomState(7)
    xyz = (rng.rand(n_frames, topology.n_atoms, 3) * 0.5).astype(np.float32)
    return mdtraj.Trajectory(xyz=xyz, topology=topology)


def _two_residue_system(mdtraj, n_frames=4, offset_nm=0.15):
    """Topology/trajectory with residues RESA and RESB ``offset_nm`` apart."""

    topology = mdtraj.Topology()
    chain = topology.add_chain()
    for name in ("RESA", "RESB"):
        residue = topology.add_residue(name, chain)
        for index in range(3):
            topology.add_atom("C{}".format(index + 1), mdtraj.element.carbon, residue)

    xyz = np.zeros((n_frames, topology.n_atoms, 3), dtype=np.float32)
    for index in range(3):
        # Residues are separated along x by exactly ``offset_nm``; the y offset
        # keeps atoms within a residue distinct.
        xyz[:, index, :] = (0.0, index * 0.1, 0.0)
        xyz[:, 3 + index, :] = (offset_nm, index * 0.1, 0.0)
    return topology, mdtraj.Trajectory(xyz=xyz, topology=topology)


def _protein_topology(mdtraj, n_residues=4):
    topology = mdtraj.Topology()
    chain = topology.add_chain()
    for index in range(n_residues):
        residue = topology.add_residue("ALA", chain, resSeq=index + 1)
        topology.add_atom("N", mdtraj.element.nitrogen, residue)
        topology.add_atom("CA", mdtraj.element.carbon, residue)
        topology.add_atom("C", mdtraj.element.carbon, residue)
    return topology


# ---------------------------------------------------------------------------
# build_feature_blocks: pair expansion
# ---------------------------------------------------------------------------


def test_all_mode_expands_cartesian_product(top):
    blocks = build_feature_blocks(_cfg(_dist_block(mode="all")), top)
    assert len(blocks) == 1
    assert len(blocks[0].pairs) == 2 * 3


def test_min_mode_one_feature_per_pair(top):
    blocks = build_feature_blocks(_cfg(_dist_block(mode="min")), top)
    block = blocks[0]
    assert len(block.pairs) == 1
    assert (block.pairs[0].i, block.pairs[0].j) == (-1, -1)
    assert block.pairs[0].label == "min(a,b)"
    assert len(block.meta["group_pairs"]) == 1
    atoms_a, atoms_b = block.meta["group_pairs"][0]
    assert tuple(atoms_a) == (0, 1)
    assert tuple(atoms_b) == (2, 3, 4)


def test_explicit_mode_accepts_atom_index_pairs(top):
    block_cfg = _dist_block(mode="explicit", pairs=((0, 2), (1, 4)))
    blocks = build_feature_blocks(_cfg(block_cfg), top)
    block = blocks[0]
    assert [(pair.i, pair.j) for pair in block.pairs] == [(0, 2), (1, 4)]
    assert block.meta["mode"] == "explicit"


def test_explicit_integer_pairs_load_from_yaml(tmp_path, top):
    pytest.importorskip("yaml")
    path = tmp_path / "msm.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: explicit\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj.xtc"]\n'
        "features:\n"
        "  - name: explicit_pairs\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 2]]\n"
    )

    cfg = load_config(path)
    assert cfg.features[0].pairs == ((0, 2),)

    block = build_feature_blocks(cfg, top)[0]
    assert [(pair.i, pair.j) for pair in block.pairs] == [(0, 2)]


def test_max_pairs_guard(top):
    with pytest.raises(ConfigError, match="max_pairs") as excinfo:
        build_feature_blocks(_cfg(_dist_block(max_pairs=2)), top)
    assert "mode: min" in str(excinfo.value)


def test_max_pairs_guard_runs_before_expansion(monkeypatch, mdtraj):
    # 100 x 100 would build 10k AtomPairs under the old late guard; the
    # pre-expansion check must reject it without constructing a single pair.
    topology = mdtraj.Topology()
    chain = topology.add_chain()
    residue = topology.add_residue("BIG", chain)
    for index in range(200):
        topology.add_atom("C{}".format(index + 1), mdtraj.element.carbon, residue)
    selection_a = "index " + " ".join(str(i) for i in range(100))
    selection_b = "index " + " ".join(str(i) for i in range(100, 200))
    block_cfg = FeatureBlockConfig(
        name="big",
        kind="distances",
        selections=(SelectionSpec("a", selection_a), SelectionSpec("b", selection_b)),
        pairs=(("a", "b"),),
        mode="all",
        max_pairs=50,
    )

    constructed = []
    real_atom_pair = features.AtomPair

    def counting_atom_pair(i, j, label):
        constructed.append((i, j))
        return real_atom_pair(i, j, label)

    monkeypatch.setattr(features, "AtomPair", counting_atom_pair)
    with pytest.raises(ConfigError, match="max_pairs"):
        build_feature_blocks(_cfg(block_cfg), topology)
    assert constructed == []


def test_unknown_selection_raises_config_error(top):
    block_cfg = _dist_block(
        selections=(SelectionSpec("a", "name NOPE"), SelectionSpec("b", "name C3"))
    )
    with pytest.raises(ConfigError, match="NOPE"):
        build_feature_blocks(_cfg(block_cfg), top)


# ---------------------------------------------------------------------------
# compute_block: distances
# ---------------------------------------------------------------------------


def test_distance_values_match_manual(top, mdtraj):
    block = build_feature_blocks(_cfg(_dist_block()), top)[0]
    traj = _distinct_traj(mdtraj, top)

    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 6)
    assert values.dtype == np.float32
    first = block.pairs[0]
    manual = (
        np.linalg.norm(traj.xyz[0, first.i] - traj.xyz[0, first.j]) * 10.0
    )
    assert np.allclose(values[0, 0], manual)


def test_min_mode_matches_manual_group_minimum(top, mdtraj):
    block = build_feature_blocks(_cfg(_dist_block(mode="min")), top)[0]
    traj = _distinct_traj(mdtraj, top)

    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 1)
    atoms_a, atoms_b = block.meta["group_pairs"][0]
    manual = min(
        np.linalg.norm(traj.xyz[0, i] - traj.xyz[0, j])
        for i in atoms_a
        for j in atoms_b
    )
    assert np.allclose(values[0, 0], manual * 10.0)


def test_explicit_mode_computes_requested_pairs(top, mdtraj):
    block_cfg = _dist_block(mode="explicit", pairs=((0, 2), (1, 4)))
    block = build_feature_blocks(_cfg(block_cfg), top)[0]
    traj = _distinct_traj(mdtraj, top)

    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 2)
    manual = np.linalg.norm(traj.xyz[0, 1] - traj.xyz[0, 4]) * 10.0
    assert np.allclose(values[0, 1], manual)


# ---------------------------------------------------------------------------
# compute_block: contacts
# ---------------------------------------------------------------------------


def _contacts_block(**overrides):
    values = dict(
        name="contacts",
        kind="contacts",
        selections=(
            SelectionSpec("a", "resname RESA"),
            SelectionSpec("b", "resname RESB"),
        ),
        pairs=(("a", "b"),),
        cutoff_nm=0.5,
        scheme="closest-heavy",
    )
    values.update(overrides)
    return FeatureBlockConfig(**values)


def test_contacts_shape_and_values(mdtraj):
    topology, traj = _two_residue_system(mdtraj)
    block = build_feature_blocks(_cfg(_contacts_block()), topology)[0]

    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 1)
    assert values.dtype == np.float32
    # 0.15 nm separation -> 1.5 A, kept as a continuous distance (not 0/1).
    assert np.allclose(values[:, 0], 1.5)
    assert block.meta["residue_pairs"] == [(0, 1)]
    assert len(block.meta["residue_pairs"]) == values.shape[1]


def test_contacts_cutoff_drops_columns(mdtraj):
    topology, traj = _two_residue_system(mdtraj)
    block = build_feature_blocks(_cfg(_contacts_block(cutoff_nm=0.001)), topology)[0]

    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 0)
    assert block.meta["residue_pairs"] == []


def test_contacts_reuse_fixed_residue_pairs(mdtraj):
    # The first trajectory selects the contact columns; a later trajectory
    # whose geometry would have dropped them must still emit the same columns.
    topology, close_traj = _two_residue_system(mdtraj, offset_nm=0.15)
    block = build_feature_blocks(_cfg(_contacts_block()), topology)[0]

    first = compute_block(block, close_traj)
    assert first.shape == (close_traj.n_frames, 1)
    assert block.meta["residue_pairs"] == [(0, 1)]

    far_xyz = close_traj.xyz.copy()
    far_xyz[:, 3:, 0] += 2.0  # push RESB far beyond the 0.5 nm cutoff
    far_traj = mdtraj.Trajectory(xyz=far_xyz, topology=topology)

    second = compute_block(block, far_traj)
    assert second.shape == (far_traj.n_frames, 1)
    assert np.allclose(second[:, 0], 21.5)
    assert block.meta["residue_pairs"] == [(0, 1)]


def test_contacts_requires_cutoff(top):
    block_cfg = _contacts_block(cutoff_nm=None)
    with pytest.raises(ConfigError, match="cutoff_nm"):
        build_feature_blocks(_cfg(block_cfg), top)


# ---------------------------------------------------------------------------
# compute_block: dihedrals
# ---------------------------------------------------------------------------


def test_phi_psi_shape_and_indices(mdtraj):
    topology = _protein_topology(mdtraj, n_residues=4)
    traj = _distinct_traj(mdtraj, topology, n_frames=3)
    block_cfg = FeatureBlockConfig(name="phi_psi", kind="dihedrals", type="phi_psi")
    block = build_feature_blocks(_cfg(block_cfg), topology)[0]

    values = compute_block(block, traj)

    # 4 residues -> 3 phi + 3 psi dihedrals.
    assert values.shape == (traj.n_frames, 6)
    assert values.dtype == np.float32
    assert np.asarray(block.meta["phi_indices"]).shape == (3, 4)
    assert np.asarray(block.meta["psi_indices"]).shape == (3, 4)


def test_dihedrals_rejects_unknown_type(top):
    block_cfg = FeatureBlockConfig(name="bad", kind="dihedrals", type="omega")
    with pytest.raises(ConfigError, match="phi_psi"):
        build_feature_blocks(_cfg(block_cfg), top)


# ---------------------------------------------------------------------------
# compute_block: RMSD
# ---------------------------------------------------------------------------


def test_rmsd_requires_reference(top):
    block_cfg = FeatureBlockConfig(
        name="rmsd", kind="rmsd", selection="name C1 C2 C3 C4 C5"
    )
    with pytest.raises(ConfigError, match="reference"):
        build_feature_blocks(_cfg(block_cfg), top)


def test_rmsd_zero_for_reference_frame(toy_traj, top, mdtraj):
    traj = mdtraj.load(str(toy_traj.paths[0]), top=top)
    reference = mdtraj.Trajectory(xyz=traj.xyz[:1].copy(), topology=top)
    block_cfg = FeatureBlockConfig(
        name="rmsd", kind="rmsd", selection="name C1 C2 C3 C4 C5"
    )

    block = build_feature_blocks(_cfg(block_cfg), top, reference=reference)[0]
    values = compute_block(block, traj)

    assert values.shape == (traj.n_frames, 1)
    assert values.dtype == np.float32
    assert values[0, 0] == pytest.approx(0.0, abs=1e-5)
    assert tuple(block.meta["atom_indices"]) == (0, 1, 2, 3, 4)


def test_rmsd_reports_angstroms(toy_traj, top, mdtraj):
    # A 0.1 nm internal deformation must show up as ~0.5 A after optimal
    # superposition, not ~0.05 (mdtraj's native nm).
    traj = mdtraj.load(str(toy_traj.paths[0]), top=top)
    reference_xyz = traj.xyz[:1].copy()
    reference_xyz[0, 0, 0] += 0.1  # nm
    reference = mdtraj.Trajectory(xyz=reference_xyz, topology=top)
    block_cfg = FeatureBlockConfig(
        name="rmsd", kind="rmsd", selection="name C1 C2"
    )

    block = build_feature_blocks(_cfg(block_cfg), top, reference=reference)[0]
    values = compute_block(block, traj)

    manual_nm = mdtraj.rmsd(traj, reference, atom_indices=np.array([0, 1]))[0]
    expected_angstrom = manual_nm * 10.0
    assert expected_angstrom > 0.1  # guards against the missing x10
    assert values[0, 0] == pytest.approx(expected_angstrom, rel=1e-4)


# ---------------------------------------------------------------------------
# FeatureManifest
# ---------------------------------------------------------------------------


def test_manifest_json_round_trip(tmp_path):
    manifest = FeatureManifest(
        blocks=[
            {
                "name": "dna_protein",
                "kind": "distances",
                "start": 0,
                "stop": 6,
                "n_features": 6,
            }
        ],
        n_features=6,
    )
    path = tmp_path / "features" / "manifest.json"

    manifest.save(path)
    raw = json.loads(path.read_text())

    assert raw["n_features"] == 6
    assert set(raw["blocks"][0]) == {"name", "kind", "start", "stop", "n_features"}
    assert FeatureManifest.load(path) == manifest


def test_manifest_does_not_require_numpy_arrays(tmp_path):
    # A contacts block's meta can hold arrays after compute; the manifest entry
    # itself must stay plain JSON (no numpy arrays were written).
    manifest = FeatureManifest(
        blocks=[
            {
                "name": "contacts",
                "kind": "contacts",
                "start": 0,
                "stop": 1,
                "n_features": 1,
            }
        ],
        n_features=1,
    )
    path = tmp_path / "manifest.json"
    manifest.save(path)
    assert "residue_pairs" not in path.read_text()


def test_min_mode_rejects_overlapping_selections(top):
    block_cfg = _dist_block(
        mode="min",
        selections=(
            SelectionSpec("a", "name C1 C2"),
            SelectionSpec("b", "name C2 C3"),
        ),
    )
    with pytest.raises(ConfigError, match="disjoint"):
        build_feature_blocks(_cfg(block_cfg), top)


def test_min_mode_rejects_oversized_atom_groups(top, monkeypatch):
    # 2 x 3 = 6 atom pairs would exceed a lowered bound, so the builder must
    # reject it before materializing the per-chunk distance cube.
    monkeypatch.setattr(features, "_MIN_MODE_MAX_ATOM_PAIRS", 4)
    with pytest.raises(ConfigError, match="input.stride"):
        build_feature_blocks(_cfg(_dist_block(mode="min")), top)


def test_manifest_entry_records_bounded_distance_metadata(top):
    block = build_feature_blocks(_cfg(_dist_block(mode="all")), top)[0]

    entry = features.manifest_entry(block, start=0, stop=6, n_features=6)

    assert entry["mode"] == "all"
    assert entry["selections"] == [
        {"name": "a", "selection": "name C1 C2"},
        {"name": "b", "selection": "name C3 C4 C5"},
    ]
    assert entry["pairs_count"] == 6
    assert len(entry["pairs_hash"]) == 64
    assert "pairs" not in entry  # all-mode pair lists stay out of the manifest


def test_manifest_entry_records_explicit_pairs(top):
    block = build_feature_blocks(
        _cfg(_dist_block(mode="explicit", pairs=((0, 2), (1, 4)))), top
    )[0]

    entry = features.manifest_entry(block, start=0, stop=2, n_features=2)

    assert entry["pairs"] == [[0, 2], [1, 4]]
    assert entry["pairs_count"] == 2
    assert len(entry["pairs_hash"]) == 64


# ---------------------------------------------------------------------------
# Dataclass shape
# ---------------------------------------------------------------------------


def test_dataclasses_keep_named_fields():
    pair = AtomPair(i=1, j=2, label="x")
    block = FeatureBlock(name="b", kind="distances", pairs=(pair,), meta={"k": 1})
    assert (block.name, block.kind, block.pairs, block.meta) == (
        "b",
        "distances",
        (pair,),
        {"k": 1},
    )

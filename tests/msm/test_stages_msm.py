"""Integration tests for the ``featurize``, ``tica`` and ``cluster`` stages.

The fixtures in :mod:`tests.msm.conftest` build a real ``msm.yaml`` and run the
stages through the same ``build_stages`` / ``execute`` path the CLI uses, so
these tests exercise artifact names and shapes end to end.
"""

import csv
import json
from types import SimpleNamespace

import numpy as np
import pytest

from pdb_md.msm.cli import stage_factories
from pdb_md.msm.config import load_config
from pdb_md.msm.errors import ConfigError, PreflightError
from pdb_md.msm.io import TimeMeta

TOY_DT_PS = 10.0
TOY_LAG_NS = 0.01


def test_featurize_tica_cluster_on_toy(toy_run):
    run = toy_run
    assert (run / "features/manifest.json").is_file()
    assert (run / "features/time_meta.json").is_file()
    assert (run / "features/distances.npy").is_file()
    assert (run / "tica/meta.json").is_file()
    assert (run / "cluster/meta.json").is_file()

    features = np.load(run / "features/distances.npy")
    assert features.ndim == 2
    assert features.shape == (60, 5)

    proj = np.load(run / "tica/projection.npy")
    assert proj.ndim == 2 and proj.shape == (60, 2)

    eigenvalues = np.load(run / "tica/eigenvalues.npy")
    assert eigenvalues.ndim == 1

    dtrajs = np.load(run / "cluster/dtrajs.npy", allow_pickle=True)
    assert dtrajs.shape[0] == 2
    assert dtrajs[0].dtype.kind == "i"
    assert len(dtrajs[0]) == 30 and len(dtrajs[1]) == 30

    centers = np.load(run / "cluster/centers.npy")
    assert centers.shape == (4, 2)


def test_stage_factories_registers_the_three_stages():
    factories = stage_factories()
    assert {"featurize", "tica", "cluster"} <= set(factories)


# ---------------------------------------------------------------------------
# Contacts: a fixed residue-pair column set is reused across trajectories
# ---------------------------------------------------------------------------


def _two_residue_topology(mdtraj):
    topology = mdtraj.Topology()
    chain = topology.add_chain()
    for index, name in enumerate(("ALA", "GLY")):
        residue = topology.add_residue(name, chain, resSeq=index + 1)
        for atom in range(3):
            topology.add_atom(
                "C{}".format(atom + 1), mdtraj.element.carbon, residue
            )
    return topology


def _write_pair_xtc(mdtraj, path, topology, separation_nm, n_frames=30):
    xyz = np.zeros((n_frames, topology.n_atoms, 3), dtype=np.float32)
    for atom in range(3):
        xyz[:, atom, :] = (0.0, 0.1 * atom, 0.0)
        xyz[:, 3 + atom, :] = (separation_nm, 0.1 * atom, 0.0)
    times = np.arange(n_frames, dtype=float) * TOY_DT_PS
    mdtraj.Trajectory(xyz=xyz, topology=topology, time=times).save_xtc(str(path))


def _contacts_config(tmp_path):
    return load_config(_write_contacts_config(tmp_path))


def _write_contacts_config(tmp_path):
    path = tmp_path / "msm.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: contacts_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: contacts\n"
        "    kind: contacts\n"
        "    selections:\n"
        '      - {name: a, selection: "resname ALA"}\n'
        '      - {name: b, selection: "resname GLY"}\n'
        "    pairs: [[a, b]]\n"
        "    cutoff_nm: 0.5\n"
        "    scheme: closest-heavy\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: 0.01\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 2\n"
    )
    return path


def test_contacts_columns_consistent_across_trajectories(
    tmp_path, msm_runner
):
    mdtraj = pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    topology = _two_residue_topology(mdtraj)
    mdtraj.Trajectory(
        xyz=np.zeros((1, topology.n_atoms, 3), dtype=np.float32),
        topology=topology,
    ).save_pdb(str(tmp_path / "top.pdb"))

    # traj_a has the residues within the cutoff; traj_b has them far outside
    # it.  If contacts were re-selected per trajectory, traj_b would contribute
    # zero columns and the vstack would fail; the fixed column set must instead
    # be reused so both trajectories yield one column.
    _write_pair_xtc(mdtraj, tmp_path / "traj_a.xtc", topology, 0.15)
    _write_pair_xtc(mdtraj, tmp_path / "traj_b.xtc", topology, 2.0)

    run = msm_runner(_contacts_config(tmp_path), keys=("featurize",))

    values = np.load(run / "features/contacts.npy")
    assert values.shape == (60, 1)
    assert np.allclose(values[:30], 1.5)
    assert np.allclose(values[30:], 20.0)


def _trim_config(root):
    path = root / "msm.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: trim_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "  stride: 2\n"
        "  start_ns: 0.05\n"
        "  end_ns: 0.25\n"
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
    )
    return load_config(path)


def test_featurize_honours_trim_and_stride(toy_traj, msm_runner):
    # 30 frames at 10 ps; [0.05, 0.25] ns = frames [5, 25); stride 2 -> 10.
    run = msm_runner(_trim_config(toy_traj.root), keys=("featurize",))

    import json

    data = np.load(run / "features/distances.npy")
    meta = json.loads((run / "features/time_meta.json").read_text())
    assert meta["frames_per_traj"] == [10, 10]
    assert data.shape == (20, 5)


# ---------------------------------------------------------------------------
# TimeMeta serialisation
# ---------------------------------------------------------------------------


def test_time_meta_json_round_trip(tmp_path):
    import json

    meta = TimeMeta(
        dt_ps=10.0,
        dt_ps_effective=20.0,
        frames_per_traj=(30, 15),
        total_ns=0.9,
    )
    path = tmp_path / "time_meta.json"

    path.write_text(json.dumps(meta.to_dict()) + "\n")
    restored = TimeMeta.from_dict(json.loads(path.read_text()))

    assert restored == meta
    assert restored.frames_per_traj == (30, 15)
    assert restored.lag_frames(40.0) == meta.lag_frames(40.0)


# ---------------------------------------------------------------------------
# Backend without the optional diagnostics method
# ---------------------------------------------------------------------------


class _MinimalBackend:
    """A backend exposing only the two methods these stages require."""

    name = "minimal"
    version = None

    def tica(self, features, lag_frames, dim):
        return np.zeros((sum(len(item) for item in features), dim))

    def cluster(self, projection, method, n_microstates, seed):
        labels = np.zeros(projection.shape[0], dtype=np.intp)
        centers = np.zeros((n_microstates, projection.shape[1]))
        return labels, centers


def test_tica_stage_tolerates_backend_without_diagnostics(toy_run):
    from pdb_md.msm.plan import StageContext
    from pdb_md.msm.stages.tica import TicaStage

    cfg = load_config(toy_run / "msm.yaml")
    ctx = StageContext(
        cfg=cfg,
        root=toy_run,
        state=None,
        log_dir=toy_run / "logs",
        backend=_MinimalBackend(),
    )
    TicaStage(cfg).run(ctx)

    eigenvalues = np.load(toy_run / "tica/eigenvalues.npy")
    assert eigenvalues.shape == (0,)


# ---------------------------------------------------------------------------
# build stage: connectivity trimming and implied-timescale curve
# ---------------------------------------------------------------------------


def _build_config(root, connectivity="largest", lag_ns=TOY_LAG_NS):
    """Write a complete config next to an already-featurized toy run."""

    path = root / "build_{}.yaml".format(connectivity)
    path.write_text(
        "schema_version: 1\n"
        "run_name: build_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: {lag}\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n"
        "msm:\n"
        "  lag_ns: {lag}\n"
        "  connectivity: {conn}\n"
        "validate:\n"
        "  lag_grid_ns: [0.01, 0.02, 0.03]\n".format(lag=lag_ns, conn=connectivity)
    )
    return load_config(path)


def test_disconnected_states_are_trimmed_and_mapped():
    pytest.importorskip("deeptime")
    from pdb_md.msm.msmcore import trim_to_largest_connected

    remapped, state_map = trim_to_largest_connected(
        [np.array([0, 1, 0, 1, 2, 2, 2])], 3
    )

    assert state_map.tolist() == [0, 1]
    assert len(remapped) == 1
    assert np.array_equal(remapped[0], np.array([0, 1, 0, 1]))


def test_fully_connected_states_keep_identity_map():
    pytest.importorskip("deeptime")
    from pdb_md.msm.msmcore import trim_to_largest_connected

    dtraj = np.array([0, 1, 2, 1, 0, 2, 0])

    remapped, state_map = trim_to_largest_connected([dtraj], 3)

    assert state_map.tolist() == [0, 1, 2]
    assert len(remapped) == 1
    assert np.array_equal(remapped[0], dtraj)


def test_build_writes_its_table(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")

    cfg = _build_config(toy_run)
    run = msm_runner(cfg, keys=("build",))

    its_path = run / "msm/its.csv"
    assert its_path.is_file()
    with open(its_path, newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3
    assert {"lag_frames", "lag_ns", "timescale_ns_1"} <= set(rows[0])

    timescales = [float(row["timescale_ns_1"]) for row in rows]
    assert any(np.isfinite(value) for value in timescales)


def test_build_rejects_backend_tpm_with_fewer_states(toy_run):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")

    from pdb_md.msm.backends.base import TransitionModel
    from pdb_md.msm.msmcore import trim_to_largest_connected
    from pdb_md.msm.plan import StageContext
    from pdb_md.msm.stages.build import BuildStage

    dtrajs = [
        np.asarray(dtraj, dtype=np.intp)
        for dtraj in np.load(toy_run / "cluster/dtrajs.npy", allow_pickle=True)
    ]
    centers = np.load(toy_run / "cluster/centers.npy")
    _, state_map = trim_to_largest_connected(dtrajs, centers.shape[0])
    n_expected = int(state_map.size)
    assert n_expected > 1

    n_returned = n_expected - 1

    class _TrimmingBackend:
        name = "trimming"
        version = None

        def msm(self, dtrajs, lag_frames, reversible):
            return TransitionModel(
                counts=np.zeros((n_returned, n_returned)),
                tpm=np.eye(n_returned),
                eigenvalues=np.ones(n_returned),
                lag_frames=int(lag_frames),
            )

    cfg = _build_config(toy_run)
    ctx = StageContext(
        cfg=cfg,
        root=toy_run,
        state=None,
        log_dir=toy_run / "logs",
        backend=_TrimmingBackend(),
    )
    with pytest.raises(PreflightError, match="states"):
        BuildStage(cfg).run(ctx)


def test_build_trimmed_centers_match_state_map(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")

    cfg = _build_config(toy_run)
    run = msm_runner(cfg, keys=("build",))

    state_map = np.load(run / "msm/state_map.npy")
    centers = np.load(run / "cluster/centers.npy")
    trimmed = np.load(run / "msm/centers.npy")

    assert state_map.ndim == 1
    assert np.all(np.diff(state_map) > 0)
    assert np.array_equal(trimmed, centers[state_map])


def test_build_connectivity_error_raises(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")

    # Two mutually disconnected state pairs: {0,1} and {2,3}.
    dtrajs = np.empty(2, dtype=object)
    dtrajs[0] = np.array([0, 1, 0, 1], dtype=np.intp)
    dtrajs[1] = np.array([2, 3, 2, 3], dtype=np.intp)
    np.save(toy_run / "cluster/dtrajs.npy", dtrajs, allow_pickle=True)

    cfg = _build_config(toy_run, connectivity="error")

    with pytest.raises(PreflightError) as excinfo:
        msm_runner(cfg, keys=("build",))

    message = str(excinfo.value)
    assert "dropped" in message.lower()
    assert "2" in message and "3" in message


# ---------------------------------------------------------------------------
# macro stage: PCCA+ coarse-graining
# ---------------------------------------------------------------------------


def _macro_config(root, n_macrostates=2):
    """Write a build+macro config next to an already-featurized toy run."""

    path = root / "macro.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: macro_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: {lag}\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n"
        "msm:\n"
        "  lag_ns: {lag}\n"
        "macro:\n"
        "  method: pcca+\n"
        "  n_macrostates: {n}\n"
        "validate:\n"
        "  lag_grid_ns: [0.01, 0.02, 0.03]\n".format(
            lag=TOY_LAG_NS,
            n="null" if n_macrostates is None else int(n_macrostates),
        )
    )
    return load_config(path)


def test_macro_memberships_and_stationary(toy_run, msm_runner):
    pytest.importorskip("deeptime")
    cfg = _macro_config(toy_run, n_macrostates=2)
    run = msm_runner(cfg, keys=("build", "macro"))

    tpm = np.load(run / "msm/tpm.npy")
    memberships = np.load(run / "macro/memberships.npy")
    assert memberships.shape == (tpm.shape[0], 2)
    assert np.allclose(memberships.sum(axis=1), 1.0, atol=1e-8)

    stationary = np.load(run / "macro/stationary.npy")
    assert stationary.shape == (2,)
    assert np.isclose(stationary.sum(), 1.0, atol=1e-8)


def test_macro_coarse_tpm_is_row_stochastic(toy_run, msm_runner):
    pytest.importorskip("deeptime")
    cfg = _macro_config(toy_run, n_macrostates=2)
    run = msm_runner(cfg, keys=("build", "macro"))

    coarse = np.load(run / "macro/coarse_tpm.npy")
    assert coarse.shape == (2, 2)
    assert np.allclose(coarse.sum(axis=1), 1.0, atol=1e-8)


def test_macro_stationary_coarse_matches_pi_times_memberships(toy_run, msm_runner):
    pytest.importorskip("deeptime")
    from pdb_md.msm.backends import get_backend

    cfg = _macro_config(toy_run, n_macrostates=2)
    run = msm_runner(cfg, keys=("build", "macro"))

    tpm = np.load(run / "msm/tpm.npy")
    memberships = np.load(run / "macro/memberships.npy")
    stationary = np.load(run / "macro/stationary.npy")

    pi = get_backend(cfg).stationary_distribution(tpm)
    assert np.isclose(pi.sum(), 1.0, atol=1e-8)
    assert np.allclose(stationary, pi @ memberships, atol=1e-8)


def test_macro_auto_estimates_n_macrostates_when_null(toy_run, msm_runner):
    import json

    pytest.importorskip("deeptime")
    cfg = _macro_config(toy_run, n_macrostates=None)
    run = msm_runner(cfg, keys=("build", "macro"))

    meta = json.loads((run / "macro/meta.json").read_text())
    assert meta["auto_estimated"] is True
    assert meta["requested_n_macrostates"] is None
    assert 2 <= meta["n_macrostates"] <= min(10, meta["n_states"])

    memberships = np.load(run / "macro/memberships.npy")
    assert memberships.shape[1] == meta["n_macrostates"]


# ---------------------------------------------------------------------------
# tpt stage: macrostate flux, pathways, and mean first-passage times
# ---------------------------------------------------------------------------


def _write_tpt_config(root, source=0, sink=1, n_macrostates=2, name="tpt.yaml"):
    """Write a build+macro+tpt config next to an already-featurized toy run."""

    path = root / name
    path.write_text(
        "schema_version: 1\n"
        "run_name: tpt_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: {lag}\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n"
        "msm:\n"
        "  lag_ns: {lag}\n"
        "macro:\n"
        "  method: pcca+\n"
        "  n_macrostates: {n}\n"
        "tpt:\n"
        "  source: {source}\n"
        "  sink: {sink}\n"
        "validate:\n"
        "  lag_grid_ns: [0.01, 0.02, 0.03]\n".format(
            lag=TOY_LAG_NS,
            n=int(n_macrostates),
            source=int(source),
            sink=int(sink),
        )
    )
    return path


@pytest.fixture
def toy_run_through_macro(toy_run, msm_runner):
    """A toy run whose ``build`` and ``macro`` stages have completed."""

    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    cfg = load_config(_write_tpt_config(toy_run))
    root = msm_runner(cfg, keys=("build", "macro"))
    return SimpleNamespace(root=root, cfg=cfg)


def test_tpt_two_state_flux(toy_run_through_macro, msm_runner):
    pytest.importorskip("deeptime")
    run = toy_run_through_macro
    root = msm_runner(run.cfg, keys=("build", "macro", "tpt"))

    with open(root / "tpt/fluxes.csv", newline="") as handle:
        header = next(csv.reader(handle))
    assert {"from", "to", "flux"} <= set(header)
    with open(root / "tpt/fluxes.csv", newline="") as handle:
        rows = list(csv.DictReader(handle))
    # One row per nonzero net-flux transition, sorted by flux descending.
    fluxes = [float(row["flux"]) for row in rows]
    assert fluxes == sorted(fluxes, reverse=True)
    for row in rows:
        assert int(row["from"]) != int(row["to"])
        assert float(row["flux"]) > 1e-12

    coarse = np.load(root / "macro/coarse_tpm.npy")
    n_macrostates = coarse.shape[0]
    assert n_macrostates == 2
    mfpt = np.load(root / "tpt/mfpt.npy")
    assert mfpt.shape == (n_macrostates, n_macrostates)
    assert np.allclose(np.diag(mfpt), 0.0, atol=1e-9)

    meta = json.loads((root / "tpt/meta.json").read_text())
    assert meta["source"] == 0
    assert meta["sink"] == 1
    assert meta["n_macrostates"] == n_macrostates
    assert meta["method"] == "tpt"
    assert meta["backend"] == "deeptime"


def test_tpt_pathways_probabilities_sum_to_one(toy_run_through_macro, msm_runner):
    pytest.importorskip("deeptime")
    run = toy_run_through_macro
    root = msm_runner(run.cfg, keys=("build", "macro", "tpt"))

    payload = json.loads((root / "tpt/pathways.json").read_text())
    assert set(payload) >= {"paths", "total_flux"}
    paths = payload["paths"]

    probabilities = []
    for entry in paths:
        assert {"states", "probability", "flux"} <= set(entry)
        states = entry["states"]
        assert len(states) >= 2
        assert states[0] == 0
        assert states[-1] == 1
        assert 0.0 <= entry["probability"] <= 1.0
        probabilities.append(entry["probability"])

    if payload["total_flux"] == 0 or not paths:
        # The file structure still has to be complete; there is nothing to
        # normalize.
        assert probabilities == [] or np.allclose(probabilities, 0.0)
    else:
        assert np.isclose(sum(probabilities), 1.0, atol=1e-8)


def test_tpt_rejects_out_of_range_source(toy_run):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")

    # The config loader already rejects an out-of-range source.
    bad_config = _write_tpt_config(
        toy_run, source=99, name="bad_tpt.yaml"
    )
    with pytest.raises(ConfigError):
        load_config(bad_config)

    # And the stage itself is defensive even if a bad config is constructed
    # programmatically (bypassing the loader).
    import dataclasses

    from pdb_md.msm.backends import get_backend
    from pdb_md.msm.config import TptConfig
    from pdb_md.msm.plan import StageContext
    from pdb_md.msm.stages.tpt import TptStage

    good = load_config(_write_tpt_config(toy_run, name="good_tpt.yaml"))
    cfg = dataclasses.replace(good, tpt=TptConfig(source=99, sink=1))
    ctx = StageContext(
        cfg=cfg,
        root=toy_run,
        state=None,
        log_dir=toy_run / "logs",
        backend=get_backend(cfg),
    )
    with pytest.raises(ConfigError):
        TptStage(cfg).run(ctx)


# ---------------------------------------------------------------------------
# report stage: figures and the markdown summary
# ---------------------------------------------------------------------------


def _write_complete_config(
    root, *, tpt=True, figures=None, name="complete.yaml", n_macrostates=2
):
    """Write a complete build→validate→macro→(tpt)→report config."""

    if figures is None:
        figures = [
            "its",
            "gmrq",
            "ck",
            "tica_projection",
            "fes",
            "network",
            "flux",
            "populations",
            "mfpt",
        ]
    tpt_block = ""
    if tpt:
        tpt_block = "tpt:\n  source: 0\n  sink: 1\n"
    path = root / name
    path.write_text(
        "schema_version: 1\n"
        "run_name: complete_toy\n"
        "workdir: .\n"
        "seed: 7\n"
        "system:\n"
        "  temperature_K: 310.0\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: {lag}\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n"
        "msm:\n"
        "  lag_ns: {lag}\n"
        "macro:\n"
        "  method: pcca+\n"
        "  n_macrostates: {n}\n"
        "validate:\n"
        "  lag_grid_ns: [0.01, 0.02]\n"
        "  dim_grid: [2]\n"
        "  microstate_grid: [2, 3, 4]\n"
        "  gmrq_folds: 2\n"
        "  gmrq_score_dim: 2\n"
        "  ck_lags: [1]\n"
        "  bootstrap: 0\n"
        "{tpt}"
        "report:\n"
        "  formats: [md]\n"
        "  figures: [{figures}]\n".format(
            lag=TOY_LAG_NS,
            n=int(n_macrostates),
            tpt=tpt_block,
            figures=", ".join(figures),
        )
    )
    return path


@pytest.fixture
def toy_complete_run(toy_run, msm_runner):
    """A toy run through build→validate→macro→tpt→report."""

    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    pytest.importorskip("matplotlib")
    cfg = load_config(_write_complete_config(toy_run))
    keys = ("build", "validate", "macro", "tpt", "report")
    root = msm_runner(cfg, keys=keys)
    return SimpleNamespace(root=root, cfg=cfg)


def test_report_writes_markdown_and_figures(toy_complete_run):
    run = toy_complete_run.root
    md = (run / "report/report.md").read_text()
    assert "## Run summary" in md and "## Reproducibility" in md
    for name in ("its", "network", "populations"):
        path = run / "report/{}.png".format(name)
        assert path.is_file()
        assert path.stat().st_size > 1024

    # Registration contract: the factory registry exposes the report stage.
    assert "report" in stage_factories()


def test_report_without_tpt_skips_flux_and_mfpt(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    pytest.importorskip("matplotlib")
    from pdb_md.msm.plan import build_stages

    cfg = load_config(
        _write_complete_config(toy_run, tpt=False, name="complete_no_tpt.yaml")
    )
    root = msm_runner(cfg, keys=("build", "validate", "macro", "report"))

    md = (root / "report/report.md").read_text().lower()
    assert "tpt" in md and "disabled" in md

    assert not (root / "report/flux.png").exists()
    assert not (root / "report/mfpt.png").exists()
    assert (root / "report/its.png").is_file()

    # Without a tpt section the stage must not even be planned or verified.
    built = [stage.key for stage in build_stages(cfg, stage_factories())]
    assert "report" in built
    assert "tpt" not in built


def test_report_fes_figure_is_written(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    pytest.importorskip("matplotlib")

    cfg = load_config(
        _write_complete_config(
            toy_run, tpt=False, figures=["fes"], name="complete_fes.yaml"
        )
    )
    root = msm_runner(cfg, keys=("build", "validate", "macro", "report"))

    path = root / "report/fes.png"
    assert path.is_file()
    assert path.stat().st_size > 1024


def test_report_degrades_to_markdown_without_matplotlib(
    toy_run, msm_runner, monkeypatch
):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    from pdb_md.msm import report as figures
    from pdb_md.msm.errors import BackendError

    def _missing_matplotlib():
        raise BackendError(
            "matplotlib is required to render MSM report figures"
        )

    monkeypatch.setattr(figures, "_require_matplotlib", _missing_matplotlib)

    cfg = load_config(
        _write_complete_config(toy_run, tpt=False, name="no_mpl.yaml")
    )
    root = msm_runner(cfg, keys=("build", "validate", "macro", "report"))

    text = (root / "report/report.md").read_text()
    assert "figures skipped: matplotlib not installed" in text
    assert "## Figures" in text
    assert not (root / "report/its.png").exists()
    assert not (root / "report/network.png").exists()


# ---------------------------------------------------------------------------
# feature manifest audit metadata
# ---------------------------------------------------------------------------


def test_manifest_records_contacts_residue_pairs(tmp_path, msm_runner):
    mdtraj = pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    topology = _two_residue_topology(mdtraj)
    mdtraj.Trajectory(
        xyz=np.zeros((1, topology.n_atoms, 3), dtype=np.float32),
        topology=topology,
    ).save_pdb(str(tmp_path / "top.pdb"))
    _write_pair_xtc(mdtraj, tmp_path / "traj_a.xtc", topology, 0.15)

    run = msm_runner(_contacts_config(tmp_path), keys=("featurize",))

    manifest = json.loads((run / "features/manifest.json").read_text())
    entry = manifest["blocks"][0]
    assert entry["residue_pairs"] == [[0, 1]]
    assert entry["cutoff_nm"] == 0.5
    assert entry["scheme"] == "closest-heavy"
    assert entry["selections"][0] == {"name": "a", "selection": "resname ALA"}


def test_manifest_records_distance_selections_and_pairs_hash(
    toy_traj, msm_runner
):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    path = toy_traj.root / "all_distances.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: all_distances\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "features:\n"
        "  - name: dna_protein\n"
        "    kind: distances\n"
        "    mode: all\n"
        "    selections:\n"
        '      - {name: a, selection: "name C1 C2"}\n'
        '      - {name: b, selection: "name C3 C4 C5"}\n'
        "    pairs: [[a, b]]\n"
    )
    cfg = load_config(path)

    run = msm_runner(cfg, keys=("featurize",))

    manifest = json.loads((run / "features/manifest.json").read_text())
    entry = manifest["blocks"][0]
    assert entry["selections"] == [
        {"name": "a", "selection": "name C1 C2"},
        {"name": "b", "selection": "name C3 C4 C5"},
    ]
    assert entry["mode"] == "all"
    assert entry["pairs_count"] == 6
    assert len(entry["pairs_hash"]) == 64
    assert "pairs" not in entry


def test_report_input_hash_covers_msm_artifacts(toy_run):
    from pdb_md.msm.stages.report import ReportStage

    cfg = load_config(toy_run / "msm.yaml")
    stage = ReportStage(cfg)
    msm_root = toy_run / "msm"
    msm_root.mkdir(exist_ok=True)
    meta = msm_root / "meta.json"
    meta.write_text("{}\n")

    before = stage.input_hash(cfg, toy_run)
    meta.write_text('{"backend": "deeptime"}\n')

    assert stage.input_hash(cfg, toy_run) != before

"""Shared synthetic trajectories for the MSM trajectory-IO tests.

Every mdtraj-backed fixture calls ``pytest.importorskip("mdtraj")`` *inside*
the fixture rather than at module scope, so the rest of ``tests/msm`` still
collects and runs on an install without the optional ``msm`` extra.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from pdb_md.msm.config import InputConfig

TOY_N_ATOMS = 5
TOY_N_FRAMES = 30
TOY_DT_PS = 10.0

#: One toy frame is 10 ps, so a 0.01 ns tICA lag is exactly one frame.
TOY_LAG_NS = 0.01


def _toy_topology(mdtraj):
    """One chain, one ``UNX`` residue, five carbon atoms named C1..C5."""

    topology = mdtraj.Topology()
    chain = topology.add_chain()
    residue = topology.add_residue("UNX", chain, resSeq=1)
    for index in range(1, TOY_N_ATOMS + 1):
        topology.add_atom("C{}".format(index), mdtraj.element.carbon, residue)
    return topology


def _write_xtc(mdtraj, path, topology, *, n_frames=TOY_N_FRAMES, dt_ps=TOY_DT_PS, times=None):
    """Write an XTC whose coordinates move linearly and whose time is uniform."""

    coordinates = np.zeros((n_frames, TOY_N_ATOMS, 3), dtype=np.float32)
    coordinates[:, :, 0] = np.arange(n_frames, dtype=np.float32)[:, None] * 0.1
    if times is None:
        times = np.arange(n_frames, dtype=float) * dt_ps
    mdtraj.Trajectory(xyz=coordinates, topology=topology, time=np.asarray(times)).save_xtc(
        str(path)
    )


@pytest.fixture
def top():
    """A 5-atom :class:`mdtraj.Topology` matching the written trajectories."""

    mdtraj = pytest.importorskip("mdtraj")
    return _toy_topology(mdtraj)


@pytest.fixture
def toy_traj(tmp_path):
    """Create ``top.pdb`` plus two 30-frame XTC files at 10 ps/frame.

    Returns a namespace with ``root`` (the directory), ``top`` (the topology),
    ``paths`` (the two trajectories, sorted) and ``write(name, **kwargs)`` for
    tests that need an extra, differently-shaped trajectory.
    """

    mdtraj = pytest.importorskip("mdtraj")
    topology = _toy_topology(mdtraj)
    mdtraj.Trajectory(
        xyz=np.zeros((1, TOY_N_ATOMS, 3), dtype=np.float32), topology=topology
    ).save_pdb(str(tmp_path / "top.pdb"))
    for name in ("traj_a.xtc", "traj_b.xtc"):
        _write_xtc(mdtraj, tmp_path / name, topology)

    def write(name, **kwargs):
        path = tmp_path / name
        _write_xtc(mdtraj, path, topology, **kwargs)
        return path

    return SimpleNamespace(
        root=tmp_path,
        top=topology,
        paths=sorted(tmp_path.glob("traj_*.xtc")),
        write=write,
    )


@pytest.fixture
def toy_cfg(tmp_path):
    """Factory returning an :class:`InputConfig` rooted at ``tmp_path``."""

    def _factory(**overrides):
        values = dict(
            topology=tmp_path / "top.pdb",
            trajectories=("traj_*.xtc",),
            pbc_state="corrected",
            stride=1,
            time_unit="auto",
            dt_ps=None,
            start_ns=None,
            end_ns=None,
        )
        values.update(overrides)
        return InputConfig(**values)

    return _factory


def _write_varied_xtc(
    mdtraj,
    path,
    topology,
    *,
    n_frames=TOY_N_FRAMES,
    dt_ps=TOY_DT_PS,
    phase=0.0,
    times=None,
):
    """Write an XTC whose atoms move out of phase, so distances vary in time.

    The plain :func:`_write_xtc` moves every atom by the same displacement,
    which makes all inter-atomic distances constant.  tICA needs a feature
    matrix with non-zero variance, so the pipeline fixtures use this writer.
    """

    frame = np.arange(n_frames, dtype=np.float64)
    coordinates = np.zeros((n_frames, int(topology.n_atoms), 3), dtype=np.float32)
    for index in range(int(topology.n_atoms)):
        coordinates[:, index, 0] = 0.1 * index + 0.08 * np.sin(
            0.25 * frame + phase + 0.4 * index
        )
        coordinates[:, index, 1] = 0.06 * np.cos(
            0.18 * frame + 0.7 * phase + 0.6 * index
        )
        coordinates[:, index, 2] = 0.03 * np.sin(
            0.11 * frame + 0.3 * phase + 0.9 * index
        )
    if times is None:
        times = np.arange(n_frames, dtype=float) * dt_ps
    mdtraj.Trajectory(
        xyz=coordinates, topology=topology, time=np.asarray(times)
    ).save_xtc(str(path))


@pytest.fixture
def msm_runner():
    """Run stages through the same plan/execute path the CLI wires up.

    Returns a callable ``run(cfg, keys=...)`` that builds the real registered
    stages, constructs the configured backend, and executes the selected keys.
    ``cfg.root`` is returned.
    """

    def _run(cfg, keys=("featurize", "tica", "cluster")):
        from pdb_md.msm.backends import get_backend
        from pdb_md.msm.cli import stage_factories
        from pdb_md.msm.plan import build_stages, compute_actions, execute
        from pdb_md.msm.state import MsmState

        stages = build_stages(cfg, stage_factories())
        selected = [stage for stage in stages if stage.key in keys]
        backend = get_backend(cfg)
        state = MsmState.load(cfg.root / "state.json", cfg.run_name)
        actions = compute_actions(selected, state, cfg, cfg.root, force=True)
        execute(
            selected,
            actions,
            state,
            cfg,
            cfg.root,
            cfg.root / "logs",
            backend=backend,
        )
        return cfg.root

    return _run


@pytest.fixture
def toy_run(tmp_path, top, msm_runner):
    """A real toy run: ``msm.yaml`` + two trajectories, featurize→tica→cluster.

    The fixture runs the stages through :func:`msm_runner` and returns the run
    root, so tests can read the produced artifacts directly.
    """

    mdtraj = pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    from pdb_md.msm.config import load_config

    mdtraj.Trajectory(
        xyz=np.zeros((1, int(top.n_atoms), 3), dtype=np.float32), topology=top
    ).save_pdb(str(tmp_path / "top.pdb"))
    _write_varied_xtc(mdtraj, tmp_path / "traj_a.xtc", top, phase=0.0)
    _write_varied_xtc(mdtraj, tmp_path / "traj_b.xtc", top, phase=1.3)

    config = tmp_path / "msm.yaml"
    config.write_text(
        "schema_version: 1\n"
        "run_name: toy_msm\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["traj_*.xtc"]\n'
        "  stride: 1\n"
        "  pbc_state: corrected\n"
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]\n"
        "decomposition:\n"
        "  method: tica\n"
        "  dim: 2\n"
        "  lag_ns: {}\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n".format(TOY_LAG_NS)
    )

    return msm_runner(load_config(config))

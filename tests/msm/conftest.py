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

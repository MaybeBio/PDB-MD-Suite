"""Tests for ``pdb_md.msm.io``: trajectory discovery, time metadata, and topology."""

import numpy as np
import pytest

from pdb_md.msm import io
from pdb_md.msm.errors import PreflightError
from pdb_md.msm.io import (
    TimeMeta,
    build_time_meta,
    check_topology_matches,
    iter_chunks,
    load_first_frame,
    load_topology,
    resolve_trajectories,
)


# ---------------------------------------------------------------------------
# resolve_trajectories
# ---------------------------------------------------------------------------


def test_resolve_trajectories_sorted_and_deduped(toy_traj, toy_cfg):
    cfg = toy_cfg(
        trajectories=("traj_b.xtc", "traj_*.xtc", "traj_a.xtc"),
    )
    paths = resolve_trajectories(cfg, toy_traj.root)
    assert [path.name for path in paths] == ["traj_a.xtc", "traj_b.xtc"]


def test_resolve_trajectories_missing_glob_raises(toy_traj, toy_cfg):
    cfg = toy_cfg(trajectories=("nope_*.xtc",))
    with pytest.raises(PreflightError, match=r"nope_\*\.xtc"):
        resolve_trajectories(cfg, toy_traj.root)


def test_resolve_trajectories_absolute_pattern(toy_traj, toy_cfg):
    absolute = str(toy_traj.root / "traj_a.xtc")
    paths = resolve_trajectories(toy_cfg(trajectories=(absolute,)), toy_traj.root)
    assert [path.name for path in paths] == ["traj_a.xtc"]


# ---------------------------------------------------------------------------
# build_time_meta
# ---------------------------------------------------------------------------


def test_stride_changes_effective_dt(toy_traj, toy_cfg, top):
    meta = build_time_meta(toy_cfg(stride=2), toy_traj.root, top)
    assert meta.dt_ps == 10.0
    assert meta.dt_ps_effective == 20.0
    assert meta.lag_frames(20.0) == 1000


def test_frames_and_total_time(toy_traj, toy_cfg, top):
    meta = build_time_meta(toy_cfg(), toy_traj.root, top)
    assert meta.frames_per_traj == (30, 30)
    assert meta.total_ns == pytest.approx(0.6)


def test_ns_time_unit_scales_dt(toy_traj, toy_cfg, top):
    meta = build_time_meta(toy_cfg(time_unit="ns"), toy_traj.root, top)
    assert meta.dt_ps == 10000.0
    assert meta.dt_ps_effective == 10000.0


def test_start_end_trim_per_trajectory(toy_traj, toy_cfg, top):
    # 0.1 ns = 100 ps = frame 10; 0.2 ns = 200 ps = frame 20 -> 10 frames.
    meta = build_time_meta(toy_cfg(start_ns=0.1, end_ns=0.2), toy_traj.root, top)
    assert meta.frames_per_traj == (10, 10)
    assert meta.total_ns == pytest.approx(0.2)


def test_trim_then_stride_counts(toy_traj, toy_cfg, top):
    meta = build_time_meta(
        toy_cfg(start_ns=0.1, end_ns=0.2, stride=2), toy_traj.root, top
    )
    assert meta.frames_per_traj == (5, 5)


def test_trim_clamps_to_trajectory_bounds(toy_traj, toy_cfg, top):
    meta = build_time_meta(
        toy_cfg(start_ns=-1.0, end_ns=1000.0), toy_traj.root, top
    )
    assert meta.frames_per_traj == (30, 30)


def test_inconsistent_dt_across_trajectories_raises(toy_traj, toy_cfg, top):
    toy_traj.write("traj_c.xtc", dt_ps=20.0)
    with pytest.raises(PreflightError, match="time step"):
        build_time_meta(toy_cfg(), toy_traj.root, top)


def test_nonuniform_time_spacing_raises(toy_traj, toy_cfg, top):
    times = np.arange(30, dtype=float) * 10.0
    times[10:] += 5.0  # one irregular jump
    toy_traj.write("traj_c.xtc", times=times)
    with pytest.raises(PreflightError, match="time step"):
        build_time_meta(toy_cfg(trajectories=("traj_c.xtc",)), toy_traj.root, top)


def test_alternating_spacing_raises(toy_traj, toy_cfg, top):
    spacings = np.where(np.arange(29) % 2 == 0, 1.0, 2.0)
    times = np.concatenate([[0.0], np.cumsum(spacings)])
    toy_traj.write("traj_c.xtc", times=times)
    with pytest.raises(PreflightError, match="time step"):
        build_time_meta(toy_cfg(trajectories=("traj_c.xtc",)), toy_traj.root, top)


def test_large_float32_offset_small_spacing_loads(toy_traj, toy_cfg, top):
    # XTC timestamps are float32; a large offset with 0.1 ps spacing must not
    # trip the uniformity check once the float32-aware tolerance is applied.
    times = 5e5 + np.arange(30, dtype=float) * 0.1
    toy_traj.write("traj_c.xtc", times=times)
    meta = build_time_meta(toy_cfg(trajectories=("traj_c.xtc",)), toy_traj.root, top)
    assert meta.frames_per_traj == (30,)
    assert meta.dt_ps == pytest.approx(0.1, abs=0.05)


def test_build_time_meta_streams_without_loading_full_trajectories(
    toy_traj, toy_cfg, top, monkeypatch
):
    def _boom(*args, **kwargs):
        raise AssertionError("build_time_meta must not call mdtraj.load")

    monkeypatch.setattr(io.md, "load", _boom)
    meta = build_time_meta(toy_cfg(), toy_traj.root, top)
    assert meta.frames_per_traj == (30, 30) and meta.dt_ps == 10.0


def _traj_with_time(mdtraj, topology, time):
    if time is None:
        # mdtraj's ``time`` setter rejects None, so override the property.
        class _NoTimeTrajectory(mdtraj.Trajectory):
            @property
            def time(self):
                return None

            @time.setter
            def time(self, value):
                pass

        return _NoTimeTrajectory(
            xyz=np.zeros((30, 5, 3), dtype=np.float32), topology=topology
        )
    return mdtraj.Trajectory(
        xyz=np.zeros((30, 5, 3), dtype=np.float32),
        topology=topology,
        time=np.asarray(time, dtype=float),
    )


def _fake_iterload(fake):
    def _iterload(path, top=None, chunk=1000, **kwargs):
        yield fake

    return _iterload


def test_missing_time_with_dt_ps_fallback(toy_traj, toy_cfg, top, monkeypatch):
    mdtraj = pytest.importorskip("mdtraj")
    fake = _traj_with_time(mdtraj, top, None)
    monkeypatch.setattr(io.md, "iterload", _fake_iterload(fake))

    meta = build_time_meta(toy_cfg(time_unit="ps", dt_ps=10.0), toy_traj.root, top)
    assert meta.dt_ps == 10.0
    assert meta.dt_ps_effective == 10.0
    assert meta.frames_per_traj == (30, 30)


def test_missing_time_without_dt_ps_raises(toy_traj, toy_cfg, top, monkeypatch):
    mdtraj = pytest.importorskip("mdtraj")
    fake = _traj_with_time(mdtraj, top, None)
    monkeypatch.setattr(io.md, "iterload", _fake_iterload(fake))

    with pytest.raises(PreflightError, match="dt_ps"):
        build_time_meta(toy_cfg(), toy_traj.root, top)


def test_all_zero_time_with_dt_ps_fallback(toy_traj, toy_cfg, top, monkeypatch):
    mdtraj = pytest.importorskip("mdtraj")
    fake = _traj_with_time(mdtraj, top, np.zeros(30, dtype=float))
    monkeypatch.setattr(io.md, "iterload", _fake_iterload(fake))

    meta = build_time_meta(toy_cfg(dt_ps=5.0), toy_traj.root, top)
    assert meta.dt_ps == 5.0


@pytest.mark.parametrize("time", [None, np.zeros(30, dtype=float)])
def test_ns_unit_does_not_scale_dt_ps_fallback(
    toy_traj, toy_cfg, top, monkeypatch, time
):
    # ``input.dt_ps`` is always picoseconds; time_unit only describes the
    # trajectory's time array, so the fallback must stay 10.0, not 10000.
    mdtraj = pytest.importorskip("mdtraj")
    fake = _traj_with_time(mdtraj, top, time)
    monkeypatch.setattr(io.md, "iterload", _fake_iterload(fake))

    meta = build_time_meta(toy_cfg(time_unit="ns", dt_ps=10.0), toy_traj.root, top)
    assert meta.dt_ps == 10.0
    assert meta.dt_ps_effective == 10.0
    assert meta.total_ns == pytest.approx(0.6)  # 2 x 30 frames x 10 ps


def test_lag_shorter_than_effective_spacing_raises(toy_traj, toy_cfg, top):
    meta = build_time_meta(toy_cfg(stride=2), toy_traj.root, top)
    with pytest.raises(PreflightError, match="shorter than"):
        meta.lag_frames(0.001)


def test_time_meta_is_dataclass_with_expected_fields():
    meta = TimeMeta(
        dt_ps=10.0,
        dt_ps_effective=20.0,
        frames_per_traj=(10, 10),
        total_ns=0.4,
    )
    assert meta.lag_frames(40.0) == 2000


# ---------------------------------------------------------------------------
# check_topology_matches
# ---------------------------------------------------------------------------


def _load_first(toy_traj, top):
    mdtraj = pytest.importorskip("mdtraj")
    return mdtraj.load(str(toy_traj.paths[0]), top=top)


def test_topology_match_passes(toy_traj, top):
    check_topology_matches(top, _load_first(toy_traj, top))


def test_topology_mismatch_raises(toy_traj, top):
    mdtraj = pytest.importorskip("mdtraj")
    bad_top = mdtraj.Topology()
    chain = bad_top.add_chain()
    residue = bad_top.add_residue("UNX", chain, resSeq=1)
    for index in range(6):
        bad_top.add_atom("C{}".format(index + 1), mdtraj.element.oxygen, residue)

    with pytest.raises(PreflightError) as excinfo:
        check_topology_matches(bad_top, _load_first(toy_traj, top))
    message = str(excinfo.value)
    assert "5" in message and "6" in message
    assert "C" in message and "O" in message


# ---------------------------------------------------------------------------
# iter_chunks
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# load_topology / load_first_frame
# ---------------------------------------------------------------------------


def test_load_topology_reads_pdb(toy_traj):
    topology = load_topology(toy_traj.root / "top.pdb")
    assert int(topology.n_atoms) == 5


def test_load_topology_wraps_failure(tmp_path):
    with pytest.raises(PreflightError, match="topology"):
        load_topology(tmp_path / "missing.pdb")


def test_load_first_frame_returns_one_frame(toy_traj, top):
    frame = load_first_frame(toy_traj.paths, top)
    assert int(frame.n_frames) == 1
    assert int(frame.n_atoms) == 5


def test_load_first_frame_without_paths_raises(top):
    with pytest.raises(PreflightError, match="reference"):
        load_first_frame([], top)


def test_iter_chunks_uses_path_index_and_stride(toy_traj, top):
    chunks_by_traj = {}
    for index, chunk in iter_chunks(toy_traj.paths, top, stride=2):
        chunks_by_traj.setdefault(index, []).append(chunk)

    assert set(chunks_by_traj) == {0, 1}
    for chunks in chunks_by_traj.values():
        assert sum(chunk.n_frames for chunk in chunks) == 15
        assert all(chunk.n_atoms == 5 for chunk in chunks)

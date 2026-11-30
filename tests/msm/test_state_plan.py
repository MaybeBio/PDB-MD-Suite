"""Tests for the MSM run-state ledger and stage planner."""

import dataclasses
import json

import numpy as np
import pytest

from pdb_md.msm.config import EngineConfig, load_config, write_template
from pdb_md.msm.errors import ConfigError, PreflightError
from pdb_md.msm.plan import (
    Action,
    StageContext,
    build_stages,
    compute_actions,
    engine_digest,
    execute,
    stage_plan,
)
from pdb_md.msm.state import (
    MsmState,
    RunLock,
    StageRecord,
    file_fingerprint,
    hash_or_missing,
    sha256_file,
    sha256_parts,
    sha256_text,
)


@pytest.fixture
def cfg(tmp_path):
    """A valid configuration; its run root is ``tmp_path``."""

    config_path = tmp_path / "msm.yaml"
    write_template(config_path)
    return load_config(config_path)


@pytest.fixture
def root(cfg):
    return cfg.root


class DummyStage:
    """Minimal stage used to exercise the planner and executor."""

    key = "featurize"
    deps = ()

    def __init__(self):
        self.ran = False

    def input_hash(self, cfg, root):
        return sha256_text("dummy-input")

    def artifacts(self, cfg, root):
        return [root / "x.npy"]

    def run(self, ctx):
        self.ran = True
        (ctx.root / "x.npy").write_bytes(b"x")

    def verify(self, cfg, root):
        assert (root / "x.npy").exists()


@pytest.fixture
def dummy_stage():
    return DummyStage()


def _factory(stage_cls, key):
    class _Stage(stage_cls):
        pass

    _Stage.key = key
    return lambda cfg: _Stage()


# ---------------------------------------------------------------------------
# Stage plan
# ---------------------------------------------------------------------------


def test_plan_has_expected_order():
    assert stage_plan() == (
        "featurize",
        "tica",
        "cluster",
        "build",
        "validate",
        "macro",
        "tpt",
        "report",
    )


def test_build_stages_keeps_plan_order_and_filters_unregistered(cfg):
    dummy_stage_cls = DummyStage
    factories = {
        "tica": _factory(dummy_stage_cls, "tica"),
        "featurize": _factory(dummy_stage_cls, "featurize"),
    }
    stages = build_stages(cfg, factories)
    assert [stage.key for stage in stages] == ["featurize", "tica"]


def test_build_stages_rejects_factory_with_wrong_key(cfg):
    factories = {"tica": _factory(DummyStage, "featurize")}
    with pytest.raises(ConfigError, match="expected 'tica'"):
        build_stages(cfg, factories)


# ---------------------------------------------------------------------------
# Hashing helpers
# ---------------------------------------------------------------------------


def test_sha256_text_known_vector():
    assert sha256_text("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_sha256_parts_is_stable_and_order_sensitive():
    assert sha256_parts(["a", {"b": 1}]) == sha256_parts(["a", {"b": 1}])
    assert sha256_parts(["a", "b"]) != sha256_parts(["b", "a"])


def test_hash_or_missing_marks_absent_files(tmp_path):
    assert hash_or_missing(tmp_path / "data" / "x.npy", tmp_path) == (
        "missing:data/x.npy"
    )


def test_hash_or_missing_hashes_existing_file(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"payload")
    assert hash_or_missing(path, tmp_path) == sha256_file(path)


def test_file_fingerprint_detects_change(tmp_path):
    path = tmp_path / "traj.xtc"
    path.write_bytes(b"a" * 128)
    before = file_fingerprint(path)
    path.write_bytes(b"b" * 128)
    assert file_fingerprint(path) != before


# ---------------------------------------------------------------------------
# MsmState persistence
# ---------------------------------------------------------------------------


def test_load_missing_state_returns_fresh_state(tmp_path):
    state = MsmState.load(tmp_path / "state.json", "t")
    assert state.run_name == "t"
    assert state.config_hash == ""
    assert state.tools == {}
    assert state.stage("featurize") is None


def test_mark_done_stores_relative_artifacts_and_round_trips(tmp_path):
    artifact = tmp_path / "features" / "block.npy"
    artifact.parent.mkdir()
    artifact.write_bytes(b"x")

    state = MsmState.load(tmp_path / "state.json", "t")
    state.set_config_hash("cfg-hash")
    state.mark_running("featurize", "input-hash")
    state.mark_done("featurize", "input-hash", [artifact])
    state.save()

    raw = json.loads((tmp_path / "state.json").read_text())
    assert raw["run_name"] == "t"
    assert raw["config_hash"] == "cfg-hash"
    assert raw["stages"]["featurize"]["artifacts"] == ["features/block.npy"]
    assert raw["stages"]["featurize"]["status"] == "done"

    loaded = MsmState.load(tmp_path / "state.json", "ignored")
    record = loaded.stage("featurize")
    assert isinstance(record, StageRecord)
    assert record.status == "done"
    assert record.input_hash == "input-hash"
    assert record.artifacts == ["features/block.npy"]
    assert record.started_at and record.finished_at
    assert record.error is None


def test_mark_failed_preserves_previous_hash_and_artifacts(tmp_path):
    state = MsmState.load(tmp_path / "state.json", "t")
    state.mark_done("featurize", "input-hash", ["features/block.npy"])
    state.mark_failed("featurize", "boom")

    record = state.stage("featurize")
    assert record.status == "failed"
    assert record.error == "boom"
    assert record.input_hash == "input-hash"
    assert record.artifacts == ["features/block.npy"]


def test_state_file_is_valid_json_after_failure(tmp_path):
    state = MsmState.load(tmp_path / "state.json", "t")
    state.mark_failed("featurize", "boom")
    state.save()
    assert json.loads((tmp_path / "state.json").read_text())["stages"]


def test_corrupt_state_json_raises_config_error(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{ this is not json")
    with pytest.raises(ConfigError, match="corrupt"):
        MsmState.load(path, "t")


def test_state_round_trips_seed(tmp_path):
    state = MsmState.load(tmp_path / "state.json", "t")
    state.seed = 42
    state.save()
    assert json.loads((tmp_path / "state.json").read_text())["seed"] == 42
    assert MsmState.load(tmp_path / "state.json", "t").seed == 42


# ---------------------------------------------------------------------------
# RunLock
# ---------------------------------------------------------------------------


def test_run_lock_is_exclusive(tmp_path):
    with RunLock(tmp_path / ".lock"):
        with pytest.raises(PreflightError, match="locked"):
            with RunLock(tmp_path / ".lock"):
                pass
    # Once released, the lock can be acquired again.
    with RunLock(tmp_path / ".lock"):
        pass


# ---------------------------------------------------------------------------
# compute_actions
# ---------------------------------------------------------------------------


def _combined(stage, cfg, root):
    """Mirror the planner's stage-hash + engine-digest combination."""

    return sha256_text(stage.input_hash(cfg, root) + engine_digest(cfg))


def test_skip_requires_hash_and_existing_artifacts(tmp_path, dummy_stage, cfg, root):
    state = MsmState.load(tmp_path / "state.json", "t")
    state.mark_done(
        "featurize", _combined(dummy_stage, cfg, root), [str(root / "x.npy")]
    )
    (root / "x.npy").write_bytes(b"x")
    action = compute_actions([dummy_stage], state, cfg, root)[0]
    assert action.decision == "skip"
    (root / "x.npy").unlink()
    assert compute_actions([dummy_stage], state, cfg, root)[0].decision == "run"


def test_changed_input_hash_forces_a_run(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", "t")
    (root / "x.npy").write_bytes(b"x")
    state.mark_done("featurize", "stale-hash", [root / "x.npy"])
    action = compute_actions([dummy_stage], state, cfg, root)[0]
    assert action.decision == "run"
    assert "input" in action.reason


def test_force_always_runs(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", "t")
    (root / "x.npy").write_bytes(b"x")
    state.mark_done(
        "featurize", dummy_stage.input_hash(cfg, root), [root / "x.npy"]
    )
    action = compute_actions([dummy_stage], state, cfg, root, force=True)[0]
    assert action.decision == "run"
    assert action.reason == "forced"


def test_unknown_stage_is_new(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", "t")
    action = compute_actions([dummy_stage], state, cfg, root)[0]
    assert action == Action("featurize", "run", "new")


# ---------------------------------------------------------------------------
# execute
# ---------------------------------------------------------------------------


def test_execute_runs_stage_records_state_and_skips_next_time(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", cfg.run_name)
    actions = compute_actions([dummy_stage], state, cfg, root)
    execute([dummy_stage], actions, state, cfg, root, root / "logs")

    assert dummy_stage.ran
    assert (root / "x.npy").exists()
    assert (root / "logs").is_dir()

    reloaded = MsmState.load(root / "state.json", cfg.run_name)
    record = reloaded.stage("featurize")
    assert record.status == "done"
    assert record.artifacts == ["x.npy"]
    assert record.input_hash == _combined(dummy_stage, cfg, root)
    assert "deeptime" in reloaded.tools
    assert set(reloaded.tools["deeptime"]) == {"available", "version"}

    dummy_stage.ran = False
    actions = compute_actions([dummy_stage], reloaded, cfg, root)
    assert actions[0].decision == "skip"
    execute([dummy_stage], actions, reloaded, cfg, root, root / "logs")
    assert not dummy_stage.ran


def test_execute_dry_run_writes_nothing(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", cfg.run_name)
    actions = compute_actions([dummy_stage], state, cfg, root)
    execute(
        [dummy_stage],
        actions,
        state,
        cfg,
        root,
        root / "logs",
        dry_run=True,
    )

    assert not dummy_stage.ran
    assert not (root / "state.json").exists()
    assert not (root / "logs").exists()


def test_execute_marks_stage_failed_and_reraises(cfg, root):
    class FailingStage(DummyStage):
        def run(self, ctx):
            raise RuntimeError("nope")

    stage = FailingStage()
    state = MsmState.load(root / "state.json", cfg.run_name)
    actions = compute_actions([stage], state, cfg, root)
    with pytest.raises(RuntimeError, match="nope"):
        execute([stage], actions, state, cfg, root, root / "logs")

    record = MsmState.load(root / "state.json", cfg.run_name).stage("featurize")
    assert record.status == "failed"
    assert record.error == "nope"


def test_stage_context_defaults_backend_to_none(cfg, root):
    state = MsmState.load(root / "state.json", cfg.run_name)
    ctx = StageContext(cfg=cfg, root=root, state=state, log_dir=root / "logs")
    assert ctx.backend is None


class ChainStage:
    """Stage with configurable deps and an input seed for invalidation tests."""

    def __init__(self, key, deps, input_seed, artifact):
        self.key = key
        self.deps = deps
        self.input_seed = input_seed
        self.artifact = artifact
        self.ran = False

    def input_hash(self, cfg, root):
        return sha256_text(self.input_seed)

    def artifacts(self, cfg, root):
        return [root / self.artifact]

    def run(self, ctx):
        self.ran = True
        (ctx.root / self.artifact).write_bytes(b"new")

    def verify(self, cfg, root):
        assert (root / self.artifact).exists()


def _done_chain(cfg, root, stages):
    state = MsmState.load(root / "state.json", cfg.run_name)
    for stage in stages:
        (root / stage.artifact).write_bytes(b"old")
        state.mark_done(
            stage.key, _combined(stage, cfg, root), [root / stage.artifact]
        )
    return state


def test_upstream_rerun_propagates_to_dependent(cfg, root):
    a = ChainStage("featurize", (), "a-v1", "a.npy")
    b = ChainStage("tica", ("featurize",), "b", "b.npy")
    state = _done_chain(cfg, root, [a, b])

    # The upstream input changed, so its action is run; b's own inputs are
    # still current, so it would be skipped without dependency propagation.
    a.input_seed = "a-v2"
    actions = compute_actions([a, b], state, cfg, root)
    assert [action.decision for action in actions] == ["run", "skip"]

    execute([a, b], actions, state, cfg, root, root / "logs")
    assert a.ran and b.ran


def test_upstream_rerun_propagates_transitively(cfg, root):
    a = ChainStage("featurize", (), "a-v1", "a.npy")
    b = ChainStage("tica", ("featurize",), "b", "b.npy")
    c = ChainStage("cluster", ("tica",), "c", "c.npy")
    state = _done_chain(cfg, root, [a, b, c])

    a.input_seed = "a-v2"
    actions = compute_actions([a, b, c], state, cfg, root)
    assert [action.decision for action in actions] == ["run", "skip", "skip"]

    execute([a, b, c], actions, state, cfg, root, root / "logs")
    assert a.ran and b.ran and c.ran


def test_changed_engine_identity_forces_a_run(cfg, root, dummy_stage):
    state = MsmState.load(root / "state.json", cfg.run_name)
    (root / "x.npy").write_bytes(b"x")
    state.mark_done(
        "featurize", _combined(dummy_stage, cfg, root), [root / "x.npy"]
    )
    assert compute_actions([dummy_stage], state, cfg, root)[0].decision == "skip"

    changed = dataclasses.replace(
        cfg, engine=EngineConfig(name="pyemma", python=cfg.engine.python)
    )
    action = compute_actions([dummy_stage], state, changed, root)[0]
    assert action.decision == "run"
    assert "input" in action.reason


def test_remap_dtrajs_keeps_negative_frames_unassigned():
    from pdb_md.msm.msmcore import remap_dtrajs

    pieces = remap_dtrajs([np.array([0, -1, 1])], np.array([0, 1]), 2)

    assert [piece.tolist() for piece in pieces] == [[0], [1]]

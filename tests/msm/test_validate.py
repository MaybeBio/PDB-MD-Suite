"""Integration tests for the ``validate`` diagnostic stage.

The stage is deliberately a read-only consumer of ``features/``: it re-runs
tICA/cluster/MSM per grid point and writes only below ``validate/``.  These
tests drive it through the same ``build_stages`` / ``execute`` path the CLI
uses, with a deliberately small grid so the suite stays fast.
"""

import csv
import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest

from pdb_md.msm.config import ValidateConfig, load_config
from pdb_md.msm.errors import BackendError, PreflightError
from pdb_md.msm.stages.validate import ValidateStage

TOY_LAG_NS = 0.01


def _validate_cfg(run_root, **overrides):
    """Load the toy config and swap in a small validate grid."""

    cfg = load_config(run_root / "msm.yaml")
    values = dict(
        dim_grid=(2,),
        microstate_grid=(2, 4),
        lag_grid_ns=(TOY_LAG_NS,),
        gmrq_folds=3,
        gmrq_train_fraction=0.5,
        gmrq_score_dim=3,
        ck_lags=(1, 2),
        bootstrap=0,
    )
    values.update(overrides)
    return replace(cfg, validate=ValidateConfig(**values))


def _read_rows(path):
    with open(path, newline="") as handle:
        return list(csv.DictReader(handle))


def test_selection_json_recommends_grid_point(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    cfg = _validate_cfg(toy_run)
    run = msm_runner(cfg, keys=("validate",))

    selection_path = run / "validate" / "selection.json"
    assert selection_path.is_file()
    selection = json.loads(selection_path.read_text())

    recommended = selection["recommended"]
    assert recommended["dim"] in cfg.validate.dim_grid
    assert recommended["n_microstates"] in cfg.validate.microstate_grid
    assert recommended["lag_ns"] == pytest.approx(TOY_LAG_NS)
    assert "criteria" in selection


def test_single_trajectory_gmrq_uses_block_split(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    # Rewrite the toy config to use exactly one trajectory, then rebuild the
    # upstream artifacts so the feature matrix matches it.
    text = (toy_run / "msm.yaml").read_text().replace(
        '["traj_*.xtc"]', '["traj_a.xtc"]'
    )
    single_yaml = toy_run / "msm_single.yaml"
    single_yaml.write_text(text)

    cfg = _validate_cfg(toy_run)
    # ``_validate_cfg`` reads msm.yaml; reload the single-trajectory one.
    cfg = replace(
        load_config(single_yaml),
        validate=cfg.validate,
    )
    run = msm_runner(
        cfg, keys=("featurize", "tica", "cluster", "validate")
    )

    rows = _read_rows(run / "validate" / "gmrq.csv")
    assert len(rows) > 0
    assert all(int(row["fold"]) >= 0 for row in rows)


def test_its_grid_columns_and_finite_timescale(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    cfg = _validate_cfg(toy_run)
    run = msm_runner(cfg, keys=("validate",))

    rows = _read_rows(run / "validate" / "its_grid.csv")
    assert len(rows) > 0
    assert {
        "dim",
        "n_microstates",
        "lag_ns",
        "lag_frames",
        "n_states_connected",
        "timescale_ns_1",
    } <= set(rows[0])

    values = [float(row["timescale_ns_1"]) for row in rows]
    assert any(np.isfinite(value) for value in values)


def test_ck_has_required_columns_and_no_lag_zero(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    cfg = _validate_cfg(toy_run)
    run = msm_runner(cfg, keys=("validate",))

    rows = _read_rows(run / "validate" / "ck.csv")
    assert len(rows) > 0
    assert {
        "macrostate_i",
        "macrostate_j",
        "lag_multiple",
        "msm_prob",
        "md_prob",
        "ci_low",
        "ci_high",
    } <= set(rows[0])

    multiples = {int(row["lag_multiple"]) for row in rows}
    assert min(multiples) >= 1
    assert max(multiples) <= len(cfg.validate.ck_lags)


def test_validate_writes_only_under_validate(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    def _snapshot(root):
        snapshot = {}
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel == "state.json" or rel.startswith("logs/"):
                continue
            if rel.startswith("validate/"):
                continue
            snapshot[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        return snapshot

    before = _snapshot(toy_run)

    cfg = _validate_cfg(toy_run)
    run = msm_runner(cfg, keys=("validate",))

    after = _snapshot(run)
    assert before == after

    for name in ("its_grid.csv", "gmrq.csv", "ck.csv", "selection.json"):
        assert (run / "validate" / name).is_file()


# ---------------------------------------------------------------------------
# C-K column semantics, lag multiples, and bookkeeping
# ---------------------------------------------------------------------------


class _FakeCkBackend:
    """A minimal backend whose C-K curves use distinct estimate/prediction values."""

    def __init__(self, msm_value, md_value):
        self.msm_value = msm_value
        self.md_value = md_value

    def tica(self, features, lag_frames, dim):
        n_frames = sum(len(feature) for feature in features)
        return np.zeros((n_frames, int(dim)))

    def cluster(self, projection, method, n_microstates, seed):
        labels = (np.arange(projection.shape[0]) % int(n_microstates)).astype(np.intp)
        centers = np.zeros((int(n_microstates), projection.shape[1]))
        return labels, centers

    def ck(self, dtrajs, lag_frames, ck_lags, n_states):
        shape = (len(ck_lags) + 1, int(n_states), int(n_states))
        estimates = np.full(shape, self.md_value)
        predictions = np.full(shape, self.msm_value)
        estimates[0] = np.eye(int(n_states))
        predictions[0] = np.eye(int(n_states))
        lagtimes = np.array(
            [0] + [int(lag_frames) * int(multiple) for multiple in ck_lags]
        )
        return {
            "lagtimes": lagtimes,
            "estimates": estimates,
            "predictions": predictions,
            "errors": np.abs(estimates - predictions),
        }


def _run_fake_ck(tmp_path, toy_run, ck_lags):
    cfg = _validate_cfg(toy_run, ck_lags=ck_lags)
    stage = ValidateStage(cfg)
    backend = _FakeCkBackend(msm_value=0.25, md_value=0.75)
    path = tmp_path / "ck.csv"
    info = stage._write_ck(
        path,
        backend,
        cfg,
        [np.zeros((20, 2))],
        (20,),
        {
            "lag_frames": 5,
            "dim": 2,
            "n_microstates": 2,
            "timescales": np.array([]),
        },
    )
    return _read_rows(path), info


def test_ck_csv_maps_msm_and_md_probabilities(tmp_path, toy_run):
    pytest.importorskip("deeptime")

    rows, _info = _run_fake_ck(tmp_path, toy_run, ck_lags=(1, 3))
    assert rows
    # deeptime ``predictions`` are the base-model (MSM) curve and
    # ``estimates`` the per-lag data (MD) estimate.
    assert {round(float(row["msm_prob"]), 6) for row in rows} == {0.25}
    assert {round(float(row["md_prob"]), 6) for row in rows} == {0.75}


def test_ck_lag_multiple_comes_from_lagtimes_not_loop_index(tmp_path, toy_run):
    pytest.importorskip("deeptime")

    rows, _info = _run_fake_ck(tmp_path, toy_run, ck_lags=(1, 3))
    assert {int(row["lag_multiple"]) for row in rows} == {1, 3}


def test_ck_status_and_metastable_counts_are_recorded(toy_run, msm_runner):
    pytest.importorskip("deeptime")

    cfg = _validate_cfg(toy_run, microstate_grid=(4,))
    cfg = replace(cfg, macro=replace(cfg.macro, n_macrostates=7))
    run = msm_runner(cfg, keys=("validate",))

    selection = json.loads((run / "validate" / "selection.json").read_text())
    ck = selection["criteria"]["ck"]
    assert ck["requested_n_metastable"] == 7
    assert ck["used_n_metastable"] < 7
    assert ck["used_n_metastable"] >= 2
    assert ck["status"] == "reduced"


def test_skipped_grid_points_are_recorded(toy_run, msm_runner, monkeypatch):
    pytest.importorskip("deeptime")

    from pdb_md.msm.backends import DeeptimeBackend

    original = DeeptimeBackend.tica

    def failing_tica(self, features, lag_frames, dim):
        if int(dim) == 3:
            raise BackendError("simulated tICA failure")
        return original(self, features, lag_frames, dim)

    monkeypatch.setattr(DeeptimeBackend, "tica", failing_tica)

    cfg = _validate_cfg(toy_run, dim_grid=(2, 3), microstate_grid=(2, 4))
    run = msm_runner(cfg, keys=("validate",))

    criteria = json.loads(
        (run / "validate" / "selection.json").read_text()
    )["criteria"]
    assert criteria["n_grid_configured"] == 4
    assert criteria["n_grid_evaluated"] == 2
    assert len(criteria["skipped_points"]) == 2
    assert {point["dim"] for point in criteria["skipped_points"]} == {3}
    assert all(
        "simulated tICA failure" in point["reason"]
        for point in criteria["skipped_points"]
    )


def test_verify_accepts_header_only_ck_only_for_insufficient_states(
    tmp_path, toy_run
):
    pytest.importorskip("deeptime")

    cfg = _validate_cfg(toy_run)
    validate_root = tmp_path / "validate"
    validate_root.mkdir()
    (validate_root / "its_grid.csv").write_text(
        "dim,n_microstates,lag_ns,lag_frames,n_states_connected,timescale_ns_1\n"
        "2,2,0.01,1,2,1.0\n"
    )
    (validate_root / "gmrq.csv").write_text(
        "dim,n_microstates,lag_ns,fold,score\n2,2,0.01,0,1.0\n"
    )
    (validate_root / "ck.csv").write_text(
        "macrostate_i,macrostate_j,lag_multiple,msm_prob,md_prob,ci_low,ci_high\n"
    )

    def _write_selection(status):
        payload = {
            "recommended": {"dim": 2, "n_microstates": 2, "lag_ns": 0.01},
            "criteria": {
                "ck": {
                    "requested_n_metastable": 7,
                    "used_n_metastable": 0,
                    "status": status,
                }
            },
        }
        (validate_root / "selection.json").write_text(json.dumps(payload))

    stage = ValidateStage(cfg)
    _write_selection("ok")
    with pytest.raises(PreflightError):
        stage.verify(cfg, tmp_path)

    _write_selection("insufficient_states")
    stage.verify(cfg, tmp_path)  # must not raise

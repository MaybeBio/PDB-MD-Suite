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

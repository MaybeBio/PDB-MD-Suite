"""End-to-end tests for the ``pdb-md msm`` command group.

These exercise the whole CLI surface -- ``doctor`` with and without a config,
``run --dry-run`` timing/feature previews, and a complete featurize -> ... ->
report run -- rather than individual helpers.  Heavy optional dependencies are
skipped per-test with ``pytest.importorskip`` so the file still collects on a
core install.
"""

import json
import subprocess
import sys

import pytest

from pdb_md.msm import cli as msm_cli
from pdb_md.msm.plan import stage_plan


def _run(*args):
    """Invoke the real CLI in a subprocess (no in-process monkeypatching)."""

    return subprocess.run(
        [sys.executable, "-m", "pdb_md.cli", *args],
        capture_output=True,
        text=True,
    )


def _write_minimal_yaml(root, trajectories=("traj_*.xtc",), pbc_state="corrected"):
    """Write a valid config whose inputs may or may not exist on disk."""

    path = root / "msm.yaml"
    path.write_text(
        "schema_version: 1\n"
        "run_name: e2e_toy\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        "  trajectories: {}\n"
        "  pbc_state: {}\n"
        "features:\n"
        "  - name: distances\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2]]\n".format(
            json.dumps(list(trajectories)), pbc_state
        )
    )
    return path


def _write_complete_yaml(root, name="complete.yaml"):
    """Write a complete build->validate->macro->tpt->report config."""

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
        "  lag_ns: 0.01\n"
        "cluster:\n"
        "  method: kcenters\n"
        "  n_microstates: 4\n"
        "msm:\n"
        "  lag_ns: 0.01\n"
        "macro:\n"
        "  method: pcca+\n"
        "  n_macrostates: 2\n"
        "validate:\n"
        "  lag_grid_ns: [0.01, 0.02]\n"
        "  dim_grid: [2]\n"
        "  microstate_grid: [2, 3, 4]\n"
        "  gmrq_folds: 2\n"
        "  gmrq_score_dim: 2\n"
        "  ck_lags: [1]\n"
        "  bootstrap: 0\n"
        "tpt:\n"
        "  source: 0\n"
        "  sink: 1\n"
        "report:\n"
        "  formats: [md]\n"
        "  figures: [its, gmrq, ck, tica_projection, fes, network, flux, "
        "populations, mfpt]\n"
    )
    return path


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def test_doctor_warns_on_raw_prod_trajectory(tmp_path):
    pytest.importorskip("mdtraj")
    cfg = _write_minimal_yaml(tmp_path, trajectories=["06_prod/rep1/x.xtc"])

    r = _run("msm", "doctor", str(cfg))

    assert "PBC" in r.stdout
    assert "06_prod" in r.stdout
    # The config is valid but its inputs do not exist: that is a preflight
    # failure, which doctor reports as exit code 1.
    assert r.returncode == 1
    # A missing trajectory/topology must be reported as an error, never a
    # Python traceback.
    assert "Traceback" not in r.stderr


@pytest.mark.parametrize("pattern", ["**/*.xtc", "rep*/*.xtc"])
def test_pbc_warnings_expands_globs(tmp_path, pattern):
    """A wildcard selecting files below 06_prod must raise a warning."""

    from pdb_md.msm.config import InputConfig
    from pdb_md.msm.io import pbc_warnings

    target = tmp_path / "06_prod" / "rep1" / "x.xtc"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")

    cfg = InputConfig(
        topology=tmp_path / "top.pdb",
        trajectories=(pattern,),
        pbc_state="corrected",
    )

    warnings = pbc_warnings(cfg, tmp_path)

    assert any(
        "PBC" in warning and "06_prod" in warning for warning in warnings
    ), warnings


def test_pbc_warnings_flags_raw_state(tmp_path):
    """``pbc_state: raw`` warns even when no trajectory is under 06_prod."""

    from pdb_md.msm.config import InputConfig
    from pdb_md.msm.io import pbc_warnings

    cfg = InputConfig(
        topology=tmp_path / "top.pdb",
        trajectories=("traj_*.xtc",),
        pbc_state="raw",
    )

    warnings = pbc_warnings(cfg, tmp_path)

    assert any(
        "PBC" in warning and "raw" in warning for warning in warnings
    ), warnings


def test_doctor_degrades_without_mdtraj(tmp_path, monkeypatch, capsys):
    from pdb_md.msm import io

    cfg = _write_minimal_yaml(tmp_path)
    monkeypatch.setattr(io, "md", None)

    # Must not raise even though the config points at a trajectory.
    msm_cli.doctor_cmd(cfg)

    out = capsys.readouterr().out
    assert "pdb-md[msm]" in out
    assert "mdtraj" in out.lower()


# ---------------------------------------------------------------------------
# run --dry-run
# ---------------------------------------------------------------------------


def test_dry_run_reports_timing_and_features(toy_run):
    r = _run("msm", "run", str(toy_run / "msm.yaml"), "--dry-run")

    assert r.returncode == 0, r.stderr
    assert "dt_ps_effective" in r.stdout
    assert "lag_frames" in r.stdout
    lower = r.stdout.lower()
    assert "feature" in lower and "estimated" in lower
    assert "Traceback" not in r.stderr


# ---------------------------------------------------------------------------
# full pipeline
# ---------------------------------------------------------------------------


def test_full_pipeline_toy(toy_run, msm_runner):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    pytest.importorskip("deeptime")
    pytest.importorskip("matplotlib")
    from pdb_md.msm.config import load_config

    cfg = load_config(_write_complete_yaml(toy_run))
    root = msm_runner(cfg, keys=stage_plan())

    assert (root / "report/report.md").is_file()
    state = json.loads((root / "state.json").read_text())
    assert all(
        state["stages"][key]["status"] == "done" for key in stage_plan()
    )

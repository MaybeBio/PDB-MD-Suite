"""Tests for the optional ``pdb-md msm`` command group."""

import subprocess
import sys

ENGINES = ("deeptime", "mdtraj", "matplotlib", "pyemma", "msmbuilder")


def _run(*args):
    return subprocess.run(
        [sys.executable, "-m", "pdb_md.cli", *args],
        capture_output=True,
        text=True,
    )


def test_msm_help_works_without_optional_deps():
    r = _run("msm", "--help")
    assert r.returncode == 0
    assert "doctor" in r.stdout


def test_top_level_help_lists_msm_group():
    r = _run("--help")
    assert r.returncode == 0
    assert "msm" in r.stdout


def test_doctor_lists_every_engine():
    r = _run("msm", "doctor")
    # Return code depends on whether the required engines are installed in the
    # interpreter running the test; only 0 (all present) or 1 (a required
    # engine is missing) are valid.
    assert r.returncode in (0, 1)
    for engine in ENGINES:
        assert engine in r.stdout


def _minimal_config(tmp_path):
    from pdb_md.msm.config import write_template

    path = tmp_path / "msm.yaml"
    write_template(path)
    return path


def test_run_dry_run_prints_plan_and_writes_nothing(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run("msm", "run", str(config), "--dry-run")
    assert r.returncode == 0, r.stderr
    for stage in (
        "featurize",
        "tica",
        "cluster",
        "build",
        "validate",
        "macro",
        "tpt",
        "report",
    ):
        assert stage in r.stdout
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "logs").exists()


def test_run_without_registered_stages_errors(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run("msm", "run", str(config))
    assert r.returncode == 2
    assert "no stages registered" in r.stderr


def test_status_without_state_says_no_run_state(tmp_path):
    r = _run("msm", "status", str(tmp_path))
    assert r.returncode == 0
    assert "no run state" in r.stdout

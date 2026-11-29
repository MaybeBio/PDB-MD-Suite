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

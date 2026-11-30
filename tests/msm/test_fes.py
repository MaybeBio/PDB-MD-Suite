"""Tests for enhanced-sampling analysis: HILLS summation, reweighting, WHAM.

These tests deliberately avoid the optional ``msm`` engines (deeptime,
mdtraj, pandas); only numpy is used.
"""

import subprocess
import sys

import numpy as np
import pytest

from pdb_md.msm.errors import MsmError
from pdb_md.msm.fes import fes_from_bias, reweight_fes, run_wham, sum_hills


def _one_hill_1d(height=10.0, sigma=0.1):
    """One 1D PLUMED hill: ``time, cv1, sigma1, height, biasf``."""

    return np.array([[0.0, 0.0, sigma, height, 1.0]])


def test_sum_hills_of_one_gaussian_matches_formula():
    V, x, y = sum_hills(_one_hill_1d(height=10.0, sigma=0.1), temp=310)

    assert V.shape == (1, x.size)
    assert y.shape == (1,)
    assert x.size == 200

    i = int(np.argmin(np.abs(x)))
    assert np.isclose(V[0, i], 10.0, atol=0.2)


def test_well_tempered_scaling():
    V, _, _ = sum_hills(_one_hill_1d(), temp=310)

    F = fes_from_bias(V, 310, bias_factor=5.0)

    assert np.allclose(F, -V / (1.0 + 5.0))


def test_plain_metadynamics_fes_is_minus_bias():
    V, _, _ = sum_hills(_one_hill_1d(), temp=310)

    F = fes_from_bias(V, 310, bias_factor=None)

    assert np.allclose(F, -V)


def test_reweight_uniform_bias_has_full_ess():
    n_frames = 50
    # columns: time, cv1, bias -- a constant bias is the uniform-weight limit.
    colvar = np.column_stack(
        [
            np.arange(n_frames, dtype=float),
            np.linspace(-1.0, 1.0, n_frames),
            np.full(n_frames, 2.0),
        ]
    )

    result = reweight_fes(colvar, bias_col=2, temp=310, bins=10, cv_cols=[1])

    assert set(result) == {"fes", "histogram", "x", "y", "ess", "n_frames"}
    assert result["n_frames"] == n_frames
    assert result["ess"] == pytest.approx(n_frames)
    assert result["y"].shape == (1,)


def test_wham_without_gmx_errors_clearly(tmp_path):
    windows = tmp_path / "windows"
    windows.mkdir()
    (windows / "tpr-files.dat").write_text("run.tpr\n")
    (windows / "pullf-files.dat").write_text("pullf.xvg\n")

    with pytest.raises(MsmError, match="gmx"):
        run_wham(windows, gmx="definitely-not-gmx", out=tmp_path)


def test_wham_names_missing_list_file(tmp_path):
    windows = tmp_path / "windows"
    windows.mkdir()
    (windows / "tpr-files.dat").write_text("run.tpr\n")

    with pytest.raises(MsmError, match="pullf-files.dat"):
        run_wham(windows, gmx="gmx", out=tmp_path)


def test_sum_hills_reads_plumed_hills_file(tmp_path):
    hills = tmp_path / "HILLS"
    hills.write_text(
        "#! FIELDS time cv1 sigma1 height biasf\n"
        "#! SET multivariate false\n"
        "0.0 0.0 0.1 10.0 1.0\n"
    )

    V, x, _ = sum_hills(hills, temp=310)

    i = int(np.argmin(np.abs(x)))
    assert np.isclose(V[0, i], 10.0, atol=0.2)


def test_fes_help_works_without_optional_deps():
    r = subprocess.run(
        [sys.executable, "-m", "pdb_md.cli", "fes", "--help"],
        capture_output=True,
        text=True,
    )

    assert r.returncode == 0, r.stderr
    for command in ("metad", "reweight", "wham"):
        assert command in r.stdout

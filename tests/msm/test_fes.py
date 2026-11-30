"""Tests for enhanced-sampling analysis: HILLS summation, reweighting, WHAM.

These tests deliberately avoid the optional ``msm`` engines (deeptime,
mdtraj, pandas); only numpy is used.
"""

import subprocess
import sys
from pathlib import Path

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

    # V(s) = -((gamma-1)/gamma) F(s)  =>  F = -V * gamma/(gamma-1)
    assert np.allclose(F, -V * 5.0 / (5.0 - 1.0))


def test_well_tempered_rejects_bias_factor_at_or_below_one():
    V, _, _ = sum_hills(_one_hill_1d(), temp=310)

    with pytest.raises(MsmError, match="bias_factor"):
        fes_from_bias(V, 310, bias_factor=1.0)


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


def test_sum_hills_two_2d_gaussians_peak_and_shape():
    # columns: time, cv1, cv2, sigma1, sigma2, height[, biasf]
    hills = np.array(
        [
            [0.0, 0.0, 0.0, 0.1, 0.1, 10.0, 1.0],
            [1.0, 0.5, -0.5, 0.1, 0.1, 5.0, 1.0],
        ]
    )

    V, x, y = sum_hills(hills, temp=310)

    assert V.shape == (y.size, x.size) == (200, 200)
    j = int(np.argmin(np.abs(x)))
    i = int(np.argmin(np.abs(y)))
    # The first hill dominates at the origin; the second is a tiny tail there.
    assert np.isclose(V[i, j], 10.0, atol=0.2)


def test_reweight_2d_fes_shape():
    n_frames = 40
    colvar = np.column_stack(
        [
            np.arange(n_frames, dtype=float),
            np.linspace(-1.0, 1.0, n_frames),
            np.linspace(1.0, -1.0, n_frames),
            np.full(n_frames, 2.0),
        ]
    )

    result = reweight_fes(colvar, bias_col=3, temp=310, bins=8, cv_cols=[1, 2])

    assert result["fes"].shape == (8, 8)
    assert result["histogram"].shape == (8, 8)
    assert result["x"].size == 8
    assert result["y"].size == 8


def test_reweight_default_cv_excludes_bias_column(tmp_path):
    colvar = tmp_path / "COLVAR"
    colvar.write_text(
        "#! FIELDS time cv1 bias\n"
        "0.0 -1.0 1.0\n"
        "1.0 0.0 2.0\n"
        "2.0 1.0 3.0\n"
    )

    result = reweight_fes(colvar, bias_col="bias", temp=310, bins=5)

    # Default CV selection must not silently make a 2D (cv1, bias) surface.
    assert result["y"].shape == (1,)
    assert result["fes"].shape == (1, 5)
    assert result["x"].size == 5


def test_reweight_cli_accepts_explicit_cv_col(tmp_path):
    colvar = tmp_path / "COLVAR"
    colvar.write_text(
        "#! FIELDS time cv1 cv2 bias\n"
        "0.0 -1.0 1.0 1.0\n"
        "1.0 0.0 0.0 2.0\n"
        "2.0 1.0 -1.0 3.0\n"
    )
    out = tmp_path / "out"

    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pdb_md.cli",
            "fes",
            "reweight",
            "--colvar",
            str(colvar),
            "--bias-col",
            "bias",
            "--cv-col",
            "cv2",
            "--out",
            str(out),
            "--temp",
            "310",
            "--bins",
            "5",
        ],
        capture_output=True,
        text=True,
    )

    assert r.returncode == 0, r.stderr
    assert (out / "effective_sample_size.json").exists()
    # A single explicit CV produces the 1D "cv1,<name>" CSV layout.
    header = (out / "fes.csv").read_text().splitlines()[0]
    assert header == "cv1,fes"


def test_wham_relative_paths_resolve_with_fake_gmx(tmp_path, monkeypatch):
    windows = tmp_path / "windows"
    windows.mkdir()
    (windows / "tpr-files.dat").write_text("run.tpr\n")
    (windows / "pullf-files.dat").write_text("pullf.xvg\n")

    log = tmp_path / "gmx.log"
    fake = tmp_path / "fake-gmx"
    fake.write_text(
        "#!/bin/sh\n"
        '{\n  echo "CWD=$PWD"\n  for arg in "$@"; do echo "ARG=$arg"; done\n'
        '} > "$FAKE_GMX_LOG"\n'
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [ "$prev" = "-o" ] || [ "$prev" = "-hist" ]; then : > "$arg"; fi\n'
        '  prev="$arg"\n'
        "done\n"
        "exit 0\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("FAKE_GMX_LOG", str(log))
    # Relative windows/out paths exercised from the tmp_path cwd.
    monkeypatch.chdir(tmp_path)

    run_wham("windows", gmx=str(fake), out="results")

    results = tmp_path / "results"
    assert (results / "pmf.xvg").exists()
    assert (results / "histo.xvg").exists()

    lines = log.read_text().splitlines()
    cwd_value = next(line[len("CWD="):] for line in lines if line.startswith("CWD="))
    assert Path(cwd_value).resolve() == windows.resolve()

    args = [line[len("ARG="):] for line in lines if line.startswith("ARG=")]
    assert args[0] == "wham"
    for flag, name in (
        ("-it", "tpr-files.dat"),
        ("-if", "pullf-files.dat"),
        ("-o", "pmf.xvg"),
        ("-hist", "histo.xvg"),
    ):
        value = Path(args[args.index(flag) + 1])
        assert value.is_absolute()
        assert value.name == name
        assert value.exists()


def test_reweight_ranges_count_must_match_cv_dimensions():
    n_frames = 10
    colvar = np.column_stack(
        [
            np.arange(n_frames, dtype=float),
            np.linspace(-1.0, 1.0, n_frames),
            np.linspace(1.0, -1.0, n_frames),
            np.ones(n_frames),
        ]
    )

    with pytest.raises(MsmError, match="ranges"):
        reweight_fes(
            colvar, bias_col=3, temp=310, bins=4, cv_cols=[1, 2], ranges=[(-1.0, 1.0)]
        )
    with pytest.raises(MsmError, match="ranges"):
        reweight_fes(
            colvar,
            bias_col=3,
            temp=310,
            bins=4,
            cv_cols=[1],
            ranges=[(-1.0, 1.0), (0.0, 1.0)],
        )

    # A bare (lo, hi) pair is accepted for a single CV.
    result = reweight_fes(
        colvar, bias_col=3, temp=310, bins=4, cv_cols=[1], ranges=(-1.0, 1.0)
    )
    assert result["fes"].shape == (1, 4)


def test_fes_help_works_without_optional_deps():
    r = subprocess.run(
        [sys.executable, "-m", "pdb_md.cli", "fes", "--help"],
        capture_output=True,
        text=True,
    )

    assert r.returncode == 0, r.stderr
    for command in ("metad", "reweight", "wham"):
        assert command in r.stdout

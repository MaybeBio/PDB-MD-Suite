"""Typer commands for ``pdb-md fes`` enhanced-sampling analysis.

Nothing imported here pulls in deeptime, mdtraj, pandas or matplotlib, so
``pdb-md fes --help`` works on a bare install.  The numerical helpers live in
:mod:`pdb_md.msm.fes` and depend on numpy only.
"""

import json
from pathlib import Path
from typing import Optional

import numpy as np
import typer

from .msm import fes as fesmod
from .msm.errors import MsmError

fes_app = typer.Typer(
    no_args_is_help=True,
    help="Enhanced-sampling analysis: metadynamics, reweighting and WHAM.",
)


def _write_grid_csv(path: Path, x, y, values, value_name: str) -> None:
    """Write a ``(ny, nx)`` grid as CSV with one row per grid point."""

    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    values = np.asarray(values, dtype=float)

    if y.size == 1 and np.all(y == 0.0):
        header = "cv1,{}".format(value_name)
        table = np.column_stack([x, values.reshape(-1)])
    else:
        xx, yy = np.meshgrid(x, y)
        header = "cv1,cv2,{}".format(value_name)
        table = np.column_stack([xx.ravel(), yy.ravel(), values.reshape(-1)])

    np.savetxt(path, table, delimiter=",", header=header, comments="")


@fes_app.command("metad")
def metad_cmd(
    hills: Path = typer.Option(..., "--hills", help="PLUMED HILLS file."),
    out: Path = typer.Option(..., "--out", help="Output directory."),
    temp: float = typer.Option(..., "--temp", help="Temperature in K."),
    bias_factor: Optional[float] = typer.Option(
        None,
        "--bias-factor",
        help="Well-tempered bias factor gamma (> 1); enables fes.csv with F = -V*gamma/(gamma-1).",
    ),
    bins: int = typer.Option(
        200,
        "--bins",
        help="Reserved for future use; the bias grid is fixed at 200 points per axis.",
    ),
):
    """Sum a PLUMED HILLS file into a bias surface."""

    del bins  # the grid resolution is fixed in pdb_md.msm.fes.sum_hills

    try:
        out.mkdir(parents=True, exist_ok=True)
        V, x, y = fesmod.sum_hills(hills, temp)
        bias_path = out / "bias_surface.csv"
        _write_grid_csv(bias_path, x, y, V, "bias")
        typer.echo("Wrote {}".format(bias_path))

        if bias_factor is not None:
            fes = fesmod.fes_from_bias(V, temp, bias_factor=bias_factor)
            fes_path = out / "fes.csv"
            _write_grid_csv(fes_path, x, y, fes, "fes")
            typer.echo("Wrote {}".format(fes_path))
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)
    except (ValueError, OSError) as exc:
        typer.echo("ERROR: {}".format(exc), err=True)
        raise typer.Exit(code=2)


def _parse_column(value: str):
    """Interpret a CLI column token as an integer index when possible."""

    try:
        return int(value)
    except ValueError:
        return value


def _parse_ranges(values):
    """Parse repeatable ``lo:hi`` / ``lo,hi`` bound tokens into tuples."""

    if not values:
        return None
    parsed = []
    for value in values:
        separator = ":" if ":" in value else ","
        low, high = value.split(separator, 1)
        parsed.append((float(low), float(high)))
    return parsed


@fes_app.command("reweight")
def reweight_cmd(
    colvar: Path = typer.Option(..., "--colvar", help="PLUMED COLVAR file."),
    bias_col: str = typer.Option(
        ..., "--bias-col", help="Bias column name (or integer index) in the COLVAR."
    ),
    out: Path = typer.Option(..., "--out", help="Output directory."),
    temp: float = typer.Option(..., "--temp", help="Temperature in K."),
    bins: int = typer.Option(100, "--bins", help="Number of histogram bins per axis."),
    cv_col: Optional[list[str]] = typer.Option(
        None,
        "--cv-col",
        help="CV column name or integer index. Repeatable; overrides the default CV columns.",
    ),
    ranges: Optional[list[str]] = typer.Option(
        None,
        "--ranges",
        help="Per-CV histogram bounds as 'lo:hi'. Repeat once per CV axis.",
    ),
):
    """Reweight a biased COLVAR trajectory into a free-energy surface."""

    cv_cols = [_parse_column(value) for value in cv_col] if cv_col else None

    try:
        out.mkdir(parents=True, exist_ok=True)
        result = fesmod.reweight_fes(
            colvar,
            bias_col,
            temp,
            bins=bins,
            ranges=_parse_ranges(ranges),
            cv_cols=cv_cols,
        )

        _write_grid_csv(
            out / "fes.csv", result["x"], result["y"], result["fes"], "fes"
        )
        _write_grid_csv(
            out / "histogram.csv",
            result["x"],
            result["y"],
            result["histogram"],
            "histogram",
        )
        ess_path = out / "effective_sample_size.json"
        with open(ess_path, "w") as handle:
            json.dump(
                {"ess": result["ess"], "n_frames": result["n_frames"]},
                handle,
                indent=2,
            )
        typer.echo("Wrote {}".format(out / "fes.csv"))
        typer.echo("Wrote {}".format(out / "histogram.csv"))
        typer.echo("Wrote {}".format(ess_path))
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)
    except (ValueError, OSError) as exc:
        typer.echo("ERROR: {}".format(exc), err=True)
        raise typer.Exit(code=2)


@fes_app.command("wham")
def wham_cmd(
    windows: Path = typer.Option(
        ..., "--windows", help="Directory holding tpr-files.dat and pullf-files.dat."
    ),
    out: Path = typer.Option(..., "--out", help="Output directory."),
    gmx: str = typer.Option("gmx", "--gmx", help="GROMACS executable."),
):
    """Run ``gmx wham`` on an umbrella-sampling window directory."""

    try:
        fesmod.run_wham(windows, gmx=gmx, out=out)
        typer.echo("Wrote {}".format(out / "pmf.xvg"))
        typer.echo("Wrote {}".format(out / "histo.xvg"))
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)
    except OSError as exc:
        typer.echo("ERROR: {}".format(exc), err=True)
        raise typer.Exit(code=2)

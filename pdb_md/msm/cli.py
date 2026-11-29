"""Typer commands for the optional ``pdb-md msm`` command group.

Only the ``doctor`` probe exists for now; later tasks add the MSM pipeline.
Nothing imported here may require the optional engines, so
``pdb-md msm --help`` works on a bare install.
"""

import typer

from .deps import check_engine

msm_app = typer.Typer(
    no_args_is_help=True,
    help="Markov state model construction and validation.",
)

#: Engines reported by ``doctor``; the first two are required.
_ENGINES = ("deeptime", "mdtraj", "matplotlib", "pyemma", "msmbuilder")
_REQUIRED = ("mdtraj", "deeptime")


@msm_app.command("doctor")
def doctor_cmd():
    """Report which optional MSM engines are available."""

    statuses = [check_engine(name) for name in _ENGINES]

    for status in statuses:
        state = "ok" if status.available else "missing"
        version = status.version or "-"
        typer.echo(
            "{:<12} {:<8} {:<12} {}".format(
                status.name, state, version, status.detail
            )
        )

    missing = [s.name for s in statuses if s.name in _REQUIRED and not s.available]
    if missing:
        typer.echo(
            "ERROR: required engine(s) unavailable: " + ", ".join(missing),
            err=True,
        )
        raise typer.Exit(code=1)

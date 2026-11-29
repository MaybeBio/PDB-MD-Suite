"""Typer commands for the optional ``pdb-md msm`` command group.

Only the ``doctor`` probe exists for now; later tasks add the MSM pipeline.
Nothing imported here may require the optional engines, so
``pdb-md msm --help`` works on a bare install.
"""

from pathlib import Path

import typer

from .config import write_template
from .deps import check_engine
from .errors import MsmError

msm_app = typer.Typer(
    no_args_is_help=True,
    help="Markov state model construction and validation.",
)

#: Engines reported by ``doctor``; the first two are required.
_ENGINES = ("deeptime", "mdtraj", "matplotlib", "pyemma", "msmbuilder")
_REQUIRED = ("mdtraj", "deeptime")


@msm_app.command("init")
def init_cmd(
    output: Path = typer.Option("msm.yaml", "--output", "-o", help="Path to write."),
    template: bool = typer.Option(
        False, "--template", help="Write the template with defaults, no prompts."
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing file."),
):
    """Generate an ``msm.yaml`` template."""

    try:
        # Task 2 writes the packaged template directly; an interactive wizard
        # can be added later without changing these options.
        write_template(output, force=force)
        typer.echo("Wrote {}".format(output))
        typer.echo("Next: pdb-md msm doctor {}".format(output))
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)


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

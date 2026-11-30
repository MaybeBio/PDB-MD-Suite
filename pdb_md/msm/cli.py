"""Typer commands for the optional ``pdb-md msm`` command group.

The command surface is ``init``, ``doctor``, ``run``, ``status`` and
``stage``.  Stage implementations are registered incrementally through
:func:`stage_factories`; until a task registers one, ``run --dry-run`` still
prints the full plan while a real run refuses to do nothing silently.

Nothing imported here may require the optional engines, so
``pdb-md msm --help`` works on a bare install.
"""

from pathlib import Path
from typing import Dict, Optional, Tuple

import typer

from .config import load_config, write_template
from .deps import check_engine
from .errors import ConfigError, MsmError
from .plan import (
    StageFactory,
    active_stage_keys,
    build_stages,
    compute_actions,
    execute,
    stage_plan,
)
from .state import MsmState, RunLock, sha256_file

msm_app = typer.Typer(
    no_args_is_help=True,
    help="Markov state model construction and validation.",
)

#: Engines reported by ``doctor``; the first two are required.
_ENGINES = ("deeptime", "mdtraj", "matplotlib", "pyemma", "msmbuilder")
_REQUIRED = ("mdtraj", "deeptime")


def stage_factories() -> Dict[str, StageFactory]:
    """Registry of stage constructors, keyed by stage key.

    Imports are deferred so ``pdb-md msm --help`` stays importable without the
    optional MSM dependencies.  Later tasks add ``validate``, ... here without
    touching the planner.
    """

    from .stages.build import BuildStage
    from .stages.cluster import ClusterStage
    from .stages.featurize import FeaturizeStage
    from .stages.macro import MacroStage
    from .stages.report import ReportStage
    from .stages.tica import TicaStage
    from .stages.tpt import TptStage
    from .stages.validate import ValidateStage

    return {
        "featurize": FeaturizeStage,
        "tica": TicaStage,
        "cluster": ClusterStage,
        "build": BuildStage,
        "validate": ValidateStage,
        "macro": MacroStage,
        "tpt": TptStage,
        "report": ReportStage,
    }


def _build_backend(cfg) -> object:
    """Construct the configured MSM backend.

    Kept as a small seam so tests can substitute a fake backend without
    importing the optional engines.  A :class:`BackendError` propagates to the
    command's normal error path (exit code 1).
    """

    from .backends import get_backend

    return get_backend(cfg)


def _select_keys(
    keys: Tuple[str, ...],
    from_key: Optional[str] = None,
    to_key: Optional[str] = None,
    only: Optional[str] = None,
) -> list:
    """Return the selected stage keys in plan order.

    ``--from`` and ``--to`` are inclusive.  ``--only`` selects exactly one key
    and takes precedence over the range options.
    """

    known = ", ".join(keys)
    if only is not None:
        if only not in keys:
            raise ConfigError(
                "unknown stage {!r}".format(only),
                hint="Known stages: {}.".format(known),
            )
        return [only]

    start = 0
    end = len(keys) - 1
    if from_key is not None:
        if from_key not in keys:
            raise ConfigError(
                "unknown --from stage {!r}".format(from_key),
                hint="Known stages: {}.".format(known),
            )
        start = keys.index(from_key)
    if to_key is not None:
        if to_key not in keys:
            raise ConfigError(
                "unknown --to stage {!r}".format(to_key),
                hint="Known stages: {}.".format(known),
            )
        end = keys.index(to_key)
    return list(keys[start : end + 1]) if start <= end else []


def _echo_actions(actions: list) -> None:
    for action in actions:
        typer.echo("{}: {} — {}".format(action.key, action.decision, action.reason))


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


def _run_pipeline(
    config: Path,
    dry_run: bool,
    yes: bool,
    from_key: Optional[str],
    to_key: Optional[str],
    only: Optional[str],
    force: bool,
) -> int:
    """Plan (and unless ``dry_run``, execute) the configured MSM pipeline.

    ``yes`` is accepted for interface parity; no confirmation prompt exists
    yet, so it currently has no effect.
    """

    cfg = load_config(config)
    keys = _select_keys(active_stage_keys(cfg), from_key, to_key, only)
    stages = build_stages(cfg, stage_factories())

    # A dry run is cheap and must remain possible before any stage is wired.
    if dry_run:
        state = MsmState.load(cfg.root / "state.json", cfg.run_name)
        by_key = {stage.key: stage for stage in stages}
        selected = [by_key[key] for key in keys if key in by_key]
        actions = {
            action.key: action
            for action in compute_actions(
                selected,
                state,
                cfg,
                cfg.root,
                force=force or only is not None,
            )
        }
        ran: "set[str]" = set()
        for key in keys:
            action = actions.get(key)
            stage = by_key.get(key)
            if stage is None:
                # No stage is wired yet; it would run once registered.
                decision, reason = "run", "no stage registered"
            elif action is None:
                decision, reason = "run", "no action computed"
            elif action.decision == "run":
                decision, reason = "run", action.reason
            elif any(dep in ran for dep in stage.deps):
                decision, reason = "run", "upstream rerun"
            else:
                decision, reason = "skip", action.reason
            typer.echo("{}: {} — {}".format(key, decision, reason))
            if decision == "run":
                ran.add(key)
        return 0

    if not stages:
        raise ConfigError("no stages registered")

    by_key = {stage.key: stage for stage in stages}
    missing = [key for key in keys if key not in by_key]
    if missing:
        raise ConfigError(
            "no stage registered for {!r}".format(missing[0]),
            hint="Registered stages: {}.".format(
                ", ".join(stage.key for stage in stages) or "<none>"
            ),
        )
    selected = [by_key[key] for key in keys]

    # Only a real run constructs the backend; ``--dry-run`` returns above.
    backend = _build_backend(cfg)

    with RunLock(cfg.root / ".lock"):
        state = MsmState.load(cfg.root / "state.json", cfg.run_name)
        state.set_config_hash(sha256_file(config))
        actions: list = compute_actions(
            selected,
            state,
            cfg,
            cfg.root,
            force=force or only is not None,
        )
        _echo_actions(actions)
        execute(
            selected,
            actions,
            state,
            cfg,
            cfg.root,
            cfg.root / "logs",
            backend=backend,
        )
    return 0


@msm_app.command("run")
def run_cmd(
    config: Path = typer.Argument(..., help="Path to msm.yaml."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the plan without running anything."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Proceed without confirmation."
    ),
    from_key: Optional[str] = typer.Option(
        None, "--from", help="First stage key to run (inclusive)."
    ),
    to_key: Optional[str] = typer.Option(
        None, "--to", help="Last stage key to run (inclusive)."
    ),
    only: Optional[str] = typer.Option(
        None, "--only", help="Run exactly this stage key (forces a rerun)."
    ),
    force: bool = typer.Option(
        False, "--force", help="Re-run stages even when their outputs are current."
    ),
):
    """Plan (and unless ``--dry-run``, execute) the configured MSM pipeline."""

    try:
        code = _run_pipeline(config, dry_run, yes, from_key, to_key, only, force)
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)
    raise typer.Exit(code)


@msm_app.command("status")
def status_cmd(
    run_dir: Optional[Path] = typer.Argument(
        None, help="Run directory holding state.json (default: cwd)."
    ),
):
    """Show the persisted stage status for a run directory."""

    run_dir = Path(run_dir) if run_dir is not None else Path.cwd()
    path = run_dir / "state.json"
    if not path.exists():
        typer.echo("no run state")
        return

    state = MsmState.load(path, run_dir.name)
    typer.echo("run: {}".format(state.run_name))
    typer.echo("{:<12} {:<8} {}".format("stage", "status", "last error"))

    keys = list(stage_plan())
    keys.extend(key for key in state.stages if key not in keys)
    for key in keys:
        record = state.stage(key)
        status = record.status if record is not None else "pending"
        error = record.error if record is not None and record.error else ""
        typer.echo("{:<12} {:<8} {}".format(key, status, error))


@msm_app.command("stage")
def stage_cmd(
    stage: str = typer.Argument(..., help="Stage key, e.g. featurize."),
    config: Path = typer.Argument(..., help="Path to msm.yaml."),
):
    """Run exactly one stage through the normal execute path."""

    try:
        cfg = load_config(config)
        if stage not in stage_plan():
            raise ConfigError(
                "unknown stage {!r}".format(stage),
                hint="Known stages: {}.".format(", ".join(stage_plan())),
            )
        stages = build_stages(cfg, stage_factories())
        if not stages:
            raise ConfigError("no stages registered")
        selected = [candidate for candidate in stages if candidate.key == stage]
        if not selected:
            raise ConfigError(
                "no stage registered for {!r}".format(stage),
                hint="Registered stages: {}.".format(
                    ", ".join(candidate.key for candidate in stages)
                ),
            )

        backend = _build_backend(cfg)
        with RunLock(cfg.root / ".lock"):
            state = MsmState.load(cfg.root / "state.json", cfg.run_name)
            state.set_config_hash(sha256_file(config))
            actions = compute_actions(
                selected, state, cfg, cfg.root, force=True
            )
            _echo_actions(actions)
            execute(
                selected,
                actions,
                state,
                cfg,
                cfg.root,
                cfg.root / "logs",
                backend=backend,
            )
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code)

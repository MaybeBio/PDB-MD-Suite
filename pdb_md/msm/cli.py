"""Typer commands for the optional ``pdb-md msm`` command group.

The command surface is ``init``, ``doctor``, ``run``, ``status``, ``stage``
and ``report``.  Stage implementations are registered incrementally through
:func:`stage_factories`; until a task registers one, ``run --dry-run`` still
prints the full plan while a real run refuses to do nothing silently.

Nothing imported here may require the optional engines, so
``pdb-md msm --help`` works on a bare install.
"""

from pathlib import Path
from typing import Dict, Optional, Tuple

import typer

from .config import _TOPOLOGY_SUFFIXES, load_config, write_template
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


def _echo_dry_run_preview(cfg) -> None:
    """Print PBC warnings plus timing/feature estimates for a dry run.

    This is entirely best-effort: when ``mdtraj`` or the inputs are unavailable
    a short note is printed instead, so a dry run never fails because a preview
    could not be computed.  Nothing is written and no backend is constructed.
    """

    from . import io

    for warning in io.pbc_warnings(cfg.input, cfg.root):
        typer.echo("WARNING: " + warning)

    if io.md is None:
        typer.echo(
            "preview: mdtraj is not available; install 'pdb-md[msm]' to report "
            "timing and feature counts.",
            err=True,
        )
        return

    try:
        paths = io.resolve_trajectories(cfg.input, cfg.root)
        top = io.load_topology(cfg.input.topology)
        meta = io.build_time_meta(cfg.input, cfg.root, top)
    except MsmError as exc:
        typer.echo(
            "preview: timing and feature counts unavailable ({})".format(
                exc.message
            ),
            err=True,
        )
        return

    typer.echo(
        "preview: trajectories={} frames={} total_ns={:.6g}".format(
            len(paths), sum(meta.frames_per_traj), meta.total_ns
        )
    )
    typer.echo(
        "preview: dt_ps_effective={:.6g} ps".format(meta.dt_ps_effective)
    )
    try:
        lag_frames = meta.lag_frames(cfg.msm.lag_ns)
        typer.echo(
            "preview: msm.lag_ns={} -> lag_frames={}".format(
                cfg.msm.lag_ns, lag_frames
            )
        )
    except MsmError as exc:
        typer.echo(
            "preview: lag_frames unavailable ({})".format(exc.message), err=True
        )

    try:
        from .features import build_feature_blocks

        reference = None
        if any(block.kind == "rmsd" for block in cfg.features):
            reference = io.load_first_frame(paths, top)
        blocks = build_feature_blocks(cfg, top, reference=reference)
        total = sum(_estimate_block_columns(block, top) for block in blocks)
        typer.echo(
            "preview: estimated feature columns={}".format(total)
        )
    except MsmError as exc:
        typer.echo(
            "preview: feature estimate unavailable ({})".format(exc.message),
            err=True,
        )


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
def doctor_cmd(
    config: Optional[Path] = typer.Argument(
        None,
        help="Optional path to msm.yaml for run-specific handoff checks.",
    ),
):
    """Report optional MSM engines and, given a config, run handoff checks."""

    # The config may select a different interpreter for the backend; probe the
    # engines there when one is configured.
    python = None
    if config is not None:
        try:
            python = load_config(config).engine.python
        except MsmError:
            # ``_doctor_config`` below reports the config error itself.
            python = None

    statuses = [check_engine(name, python) for name in _ENGINES]

    for status in statuses:
        state = "ok" if status.available else "missing"
        version = status.version or "-"
        typer.echo(
            "{:<12} {:<8} {:<12} {}".format(
                status.name, state, version, status.detail
            )
        )

    missing = [s.name for s in statuses if s.name in _REQUIRED and not s.available]
    code = 0
    if missing:
        typer.echo(
            "ERROR: required engine(s) unavailable: " + ", ".join(missing),
            err=True,
        )
        code = 1

    if config is not None:
        try:
            config_code = _doctor_config(config)
        except MsmError as exc:
            typer.echo(exc.render(), err=True)
            # ``doctor`` reports every configuration/preflight/backend failure
            # as exit code 1; warnings alone never fail.
            raise typer.Exit(1)
        if config_code and not code:
            code = 1

    if code:
        raise typer.Exit(code)


def _estimate_block_columns(block, top) -> int:
    """Estimate the number of feature columns one resolved block contributes.

    Distances/explicit and min-mode blocks carry one entry per feature in
    ``pairs``; RMSD yields one column; dihedrals are estimated from the residue
    count; contacts are bounded by the number of inter-residue pairs (the
    actual cutoff-filtered count can be smaller).
    """

    if block.kind == "rmsd":
        return 1
    if block.kind == "dihedrals":
        return max(0, 2 * (int(getattr(top, "n_residues", 0)) - 1))
    if block.kind == "contacts":
        from .features import _residue_pairs_from_groups

        group_pairs = block.meta.get("group_pairs", ())
        return len(_residue_pairs_from_groups(top, group_pairs))
    return len(block.pairs)


def _doctor_config(config: Path) -> int:
    """Run the config-specific part of ``doctor`` and return an exit code.

    The engine table has already been printed by :func:`doctor_cmd`; this
    reports the topology suffix, PBC warnings, trajectory/time metadata and an
    estimated feature count.  Missing optional pieces are reported cleanly and
    only a genuine config/preflight error yields a non-zero code.
    """

    from . import io

    cfg = load_config(config)
    typer.echo("")
    typer.echo("Configuration: {}".format(config))

    suffix = cfg.input.topology.suffix.lower()
    if suffix in _TOPOLOGY_SUFFIXES:
        typer.echo("Topology suffix: {} (ok)".format(suffix))
    else:
        typer.echo(
            "ERROR: unsupported topology suffix {!r}; mdtraj cannot read it "
            "(expected one of {})".format(
                suffix or "<none>", ", ".join(sorted(_TOPOLOGY_SUFFIXES))
            ),
            err=True,
        )
        return 1

    for warning in io.pbc_warnings(cfg.input, cfg.root):
        typer.echo("WARNING: " + warning)

    if io.md is None:
        typer.echo(
            "mdtraj is not available; skipping trajectory and feature checks."
        )
        typer.echo(
            "Install the MSM extras to enable them: pip install 'pdb-md[msm]'"
        )
        return 0

    try:
        paths = io.resolve_trajectories(cfg.input, cfg.root)
        top = io.load_topology(cfg.input.topology)
        # A one-frame read catches a topology/trajectory atom mismatch before
        # any expensive grid work; check_topology_matches raises PreflightError.
        io.check_topology_matches(top, io.load_first_frame(paths, top))
        meta = io.build_time_meta(cfg.input, cfg.root, top)
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        return 1

    typer.echo("Trajectories: {}".format(len(paths)))
    typer.echo("Frames: {}".format(sum(meta.frames_per_traj)))
    typer.echo("Total time: {:.6g} ns".format(meta.total_ns))
    typer.echo("dt_ps_effective: {:.6g} ps".format(meta.dt_ps_effective))

    try:
        lag_frames = meta.lag_frames(cfg.msm.lag_ns)
        typer.echo(
            "msm lag: {} ns -> {} frames".format(cfg.msm.lag_ns, lag_frames)
        )
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        return 1

    try:
        from .features import build_feature_blocks

        reference = None
        if any(block.kind == "rmsd" for block in cfg.features):
            reference = io.load_first_frame(paths, top)
        blocks = build_feature_blocks(cfg, top, reference=reference)
    except MsmError as exc:
        typer.echo(exc.render(), err=True)
        return 1

    total = 0
    for block in blocks:
        columns = _estimate_block_columns(block, top)
        total += columns
        typer.echo(
            "  {}: {} estimated columns ({})".format(
                block.name, columns, block.kind
            )
        )
    typer.echo("Estimated feature columns: {}".format(total))
    return 0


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
        _echo_dry_run_preview(cfg)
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
    # Warn before any work (including ``--from``/``--only`` runs) so raw PBC
    # trajectories are never silently featurized.
    from . import io

    for warning in io.pbc_warnings(cfg.input, cfg.root):
        typer.echo("WARNING: " + warning)

    backend = _build_backend(cfg)

    with RunLock(cfg.root / ".lock"):
        state = MsmState.load(cfg.root / "state.json", cfg.run_name)
        state.set_config_hash(sha256_file(config))
        state.seed = int(cfg.seed)
        actions: list = compute_actions(
            selected,
            state,
            cfg,
            cfg.root,
            force=force or only is not None,
        )
        _echo_actions(actions)
        # Pass the whole built list so ``execute`` can preflight a selected
        # stage's upstream artifacts; unselected stages have no action and are
        # skipped by the executor.
        execute(
            stages,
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
            state.seed = int(cfg.seed)
            actions = compute_actions(
                selected, state, cfg, cfg.root, force=True
            )
            _echo_actions(actions)
            # Full list so the executor can check this stage's upstream
            # artifacts; only ``selected`` has an action.
            execute(
                stages,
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


@msm_app.command("report")
def report_cmd(
    config: Path = typer.Argument(..., help="Path to msm.yaml."),
):
    """Render ``report`` for a run that already has its upstream artifacts."""

    # A thin alias for ``pdb-md msm stage report``; the report stage performs
    # the same preflight and execution path.
    stage_cmd("report", config)

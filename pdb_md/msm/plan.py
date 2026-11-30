"""Stage protocol, fixed pipeline plan, and the run/skip planner.

Stages are self-contained implementations of :class:`Stage`.  ``stage_plan``
is the single source of truth for repository order; ``build_stages`` filters
that order through a registry of factories so tasks can register stages
incrementally.  ``compute_actions`` decides per stage whether it must run, and
``execute`` performs the selected stages while keeping ``state.json`` current.

Stage modules never import one another: ``build_stages`` receives a
``factories`` mapping (stage key -> factory) so the CLI can wire them up.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Protocol, Tuple

from .config import MsmRunConfig
from .deps import AUTO_ENGINE, check_engine
from .errors import ConfigError
from .state import MsmState

#: Fixed pipeline order; independent of which stages are registered.
_STAGE_PLAN: Tuple[str, ...] = (
    "featurize",
    "tica",
    "cluster",
    "build",
    "validate",
    "macro",
    "tpt",
    "report",
)


class Stage(Protocol):
    """Structural interface every MSM pipeline stage implements."""

    key: str
    deps: Tuple[str, ...]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        """Hash of every input this stage consumes.

        Implementations must read upstream artifacts through
        :func:`pdb_md.msm.state.hash_or_missing` so that a first ``--dry-run``
        can plan before those artifacts exist.
        """
        ...

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        """Paths this stage produces."""
        ...

    def run(self, ctx: "StageContext") -> None:
        """Perform the stage's work."""
        ...

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        """Check that the stage's outputs are valid; raise on failure."""
        ...


@dataclass
class StageContext:
    """Everything a running stage needs beyond its own configuration."""

    cfg: MsmRunConfig
    root: Path
    state: MsmState
    log_dir: Path
    backend: Any = None  # populated by later tasks


@dataclass(frozen=True)
class Action:
    """The planner's verdict for one stage."""

    key: str
    decision: Literal["run", "skip"]
    reason: str


#: A factory receives the run configuration and returns a stage instance.
StageFactory = Callable[[MsmRunConfig], Stage]


def stage_plan() -> Tuple[str, ...]:
    """Return the fixed, ordered tuple of pipeline stage keys."""

    return _STAGE_PLAN


def active_stage_keys(cfg: MsmRunConfig) -> Tuple[str, ...]:
    """Return the plan keys enabled by ``cfg``.

    ``tpt`` is the only conditional stage: it needs ``tpt.source`` and
    ``tpt.sink``, so without a ``tpt`` section there is nothing to run or
    verify.  The fixed :func:`stage_plan` is left untouched for display and
    ``--from``/``--to`` bookkeeping.
    """

    if cfg.tpt is None:
        return tuple(key for key in _STAGE_PLAN if key != "tpt")
    return _STAGE_PLAN


def build_stages(
    cfg: MsmRunConfig, factories: Dict[str, StageFactory]
) -> List[Stage]:
    """Instantiate the registered stages, preserving :func:`stage_plan` order.

    Keys absent from ``factories`` and stages disabled by ``cfg`` (see
    :func:`active_stage_keys`) are skipped, so partially wired pipelines and
    no-TPT configurations still work.
    """

    enabled = set(active_stage_keys(cfg))
    stages: List[Stage] = []
    for key in _STAGE_PLAN:
        if key not in enabled:
            continue
        factory = factories.get(key)
        if factory is None:
            continue
        stage = factory(cfg)
        if stage.key != key:
            raise ConfigError(
                "factory for {!r} produced stage key {!r}, expected {!r}".format(
                    key, stage.key, key
                )
            )
        stages.append(stage)
    return stages


def _artifact_missing(artifact: str, root: Path) -> bool:
    """Return True when a recorded (usually relative) artifact is absent."""

    path = Path(artifact)
    if not path.is_absolute():
        path = Path(root) / path
    return not path.exists()


def compute_actions(
    stages: List[Stage],
    state: MsmState,
    cfg: MsmRunConfig,
    root: Path,
    force: bool = False,
) -> List[Action]:
    """Return one :class:`Action` per stage, in the same order.

    A stage is skipped only when its record is ``done``, its input hash still
    matches :meth:`Stage.input_hash`, and every recorded artifact exists below
    ``root``.  ``force`` makes every stage run with reason ``forced``.
    """

    actions: List[Action] = []
    for stage in stages:
        if force:
            actions.append(Action(stage.key, "run", "forced"))
            continue

        record = state.stage(stage.key)
        if record is None:
            actions.append(Action(stage.key, "run", "new"))
            continue
        if record.status == "failed":
            actions.append(Action(stage.key, "run", "previous run failed"))
            continue
        if record.status == "running":
            actions.append(Action(stage.key, "run", "previous run incomplete"))
            continue
        if record.status != "done":
            actions.append(Action(stage.key, "run", "not done"))
            continue

        current_hash = stage.input_hash(cfg, root)
        if record.input_hash != current_hash:
            actions.append(Action(stage.key, "run", "input changed"))
            continue

        missing = [
            artifact
            for artifact in record.artifacts
            if _artifact_missing(artifact, root)
        ]
        if missing:
            actions.append(
                Action(stage.key, "run", "missing artifact: {}".format(missing[0]))
            )
            continue

        actions.append(Action(stage.key, "skip", "up to date"))
    return actions


def _engine_name(cfg: MsmRunConfig) -> str:
    """Resolve ``engine.name == "auto"`` to the concrete default engine."""

    name = cfg.engine.name
    return AUTO_ENGINE if name in (None, "", "auto") else name


def _record_tools(state: MsmState, cfg: MsmRunConfig) -> None:
    """Record the selected engine's availability and version."""

    name = _engine_name(cfg)
    status = check_engine(name, cfg.engine.python)
    state.tools[name] = {"available": status.available, "version": status.version}


def execute(
    stages: List[Stage],
    actions: List[Action],
    state: MsmState,
    cfg: MsmRunConfig,
    root: Path,
    log_dir: Path,
    dry_run: bool = False,
    backend: Any = None,
) -> None:
    """Run every stage whose action is ``run``.

    Stages are processed in plan order and dependency invalidation is
    propagated within this invocation: a stage also runs when any of its
    ``deps`` ran, transitively, even if its precomputed action was ``skip``.
    That keeps a stale upstream artifact from leaving downstream stages
    marked current for one extra run.

    ``dry_run`` returns immediately without touching the filesystem: no state,
    no log directory, and no stage code.  Each real run is recorded as started,
    then after ``run`` + ``verify`` as done; any exception marks the stage
    failed and is re-raised unchanged.
    """

    if dry_run:
        return

    root = Path(root)
    log_dir = Path(log_dir)
    by_key = {action.key: action for action in actions}

    _record_tools(state, cfg)
    state.save()

    ran: "set[str]" = set()
    log_ready = False
    for stage in stages:
        action = by_key.get(stage.key)
        scheduled = action is not None and action.decision == "run"
        if not scheduled and not any(dep in ran for dep in stage.deps):
            continue
        if not log_ready:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_ready = True
        input_hash = stage.input_hash(cfg, root)
        state.mark_running(stage.key, input_hash)
        state.save()
        ctx = StageContext(
            cfg=cfg,
            root=root,
            state=state,
            log_dir=log_dir,
            backend=backend,
        )
        try:
            stage.run(ctx)
            stage.verify(cfg, root)
            state.mark_done(stage.key, input_hash, stage.artifacts(cfg, root))
            state.save()
        except Exception as exc:
            state.mark_failed(stage.key, str(exc))
            state.save()
            raise
        ran.add(stage.key)

"""Run configuration model, YAML loading, and validation for ``pdb-md msm``.

The single :class:`MsmRunConfig` object produced here is consumed by every MSM
stage.  Relative paths are resolved against ``workdir``, which defaults to the
directory holding ``msm.yaml``; the resulting :attr:`MsmRunConfig.root` is
``Path.resolve``-d.

Validation never stops at the first problem: every error found across the
whole document -- unknown keys at any level and bad values -- is collected and
raised in one :class:`ConfigError` whose message joins them with newlines.

PyYAML is an optional dependency, imported only when a config is loaded, so
``pdb-md msm --help`` works on a core install.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple, Union

from .errors import ConfigError

try:  # PyYAML is an optional extra; config loading is the only user.
    import yaml
except ImportError:  # pragma: no cover - exercised only without the extra
    yaml = None


_TOPOLOGY_SUFFIXES = frozenset({".gro", ".pdb", ".psf", ".prmtop", ".h5"})
_MODES = frozenset({"all", "min", "explicit"})
_FEATURE_KINDS = frozenset({"distances", "contacts", "dihedrals", "rmsd"})
_ENGINE_NAMES = frozenset({"auto", "deeptime", "pyemma", "msmbuilder"})
_PBC_STATES = frozenset({"corrected", "raw", "unknown"})
_TIME_UNITS = frozenset({"auto", "ps", "ns"})
_DECOMPOSITION_METHODS = frozenset({"tica"})
_CLUSTER_METHODS = frozenset({"kcenters", "kmeans"})
_CONNECTIVITIES = frozenset({"largest", "error"})
_MACRO_METHODS = frozenset({"pcca+"})

_ROOT_KEYS = frozenset(
    {
        "schema_version",
        "run_name",
        "workdir",
        "seed",
        "system",
        "engine",
        "input",
        "features",
        "decomposition",
        "cluster",
        "msm",
        "validate",
        "macro",
        "tpt",
        "report",
    }
)

_INPUT_KEYS = frozenset(
    {
        "topology",
        "trajectories",
        "pbc_state",
        "stride",
        "time_unit",
        "dt_ps",
        "start_ns",
        "end_ns",
    }
)

_FEATURE_KEYS = frozenset(
    {
        "name",
        "kind",
        "selections",
        "pairs",
        "mode",
        "max_pairs",
        "cutoff_nm",
        "scheme",
        "type",
        "selection",
        "reference",
    }
)

_VALIDATE_KEYS = frozenset(
    {
        "lag_grid_ns",
        "dim_grid",
        "microstate_grid",
        "gmrq_folds",
        "gmrq_train_fraction",
        "gmrq_score_dim",
        "ck_lags",
        "bootstrap",
    }
)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SystemConfig:
    temperature_K: float = 310.0


@dataclass(frozen=True)
class EngineConfig:
    name: str = "deeptime"
    python: Optional[str] = None


@dataclass(frozen=True)
class SelectionSpec:
    name: str
    selection: str


@dataclass(frozen=True)
class FeatureBlockConfig:
    name: str
    kind: str
    selections: Tuple[SelectionSpec, ...] = ()
    pairs: Tuple[Tuple[Union[str, int], Union[str, int]], ...] = ()
    mode: str = "all"
    max_pairs: int = 50000
    cutoff_nm: Optional[float] = None
    scheme: str = "closest-heavy"
    type: Optional[str] = None
    selection: Optional[str] = None
    reference: str = "frame0"


@dataclass(frozen=True)
class InputConfig:
    topology: Path
    trajectories: Tuple[str, ...]
    pbc_state: str = "unknown"
    stride: int = 1
    time_unit: str = "auto"
    dt_ps: Optional[float] = None
    start_ns: Optional[float] = None
    end_ns: Optional[float] = None


@dataclass(frozen=True)
class DecompositionConfig:
    method: str = "tica"
    dim: int = 4
    lag_ns: float = 20.0


@dataclass(frozen=True)
class ClusterConfig:
    method: str = "kcenters"
    n_microstates: int = 500


@dataclass(frozen=True)
class MsmConfig:
    lag_ns: float = 20.0
    reversible: bool = True
    connectivity: str = "largest"


@dataclass(frozen=True)
class ValidateConfig:
    lag_grid_ns: Tuple[float, ...] = (10.0, 20.0, 30.0, 40.0)
    dim_grid: Tuple[int, ...] = (2, 3, 4, 5)
    microstate_grid: Tuple[int, ...] = (100, 200, 300, 400, 500, 600, 700, 800)
    gmrq_folds: int = 50
    gmrq_train_fraction: float = 0.5
    gmrq_score_dim: int = 3
    ck_lags: Tuple[int, ...] = (1, 2, 3, 4)
    bootstrap: int = 100


@dataclass(frozen=True)
class MacroConfig:
    method: str = "pcca+"
    n_macrostates: Optional[int] = 7


@dataclass(frozen=True)
class TptConfig:
    source: int
    sink: int


@dataclass(frozen=True)
class ReportConfig:
    formats: Tuple[str, ...] = ("md",)
    figures: Tuple[str, ...] = (
        "its",
        "gmrq",
        "ck",
        "tica_projection",
        "fes",
        "network",
        "flux",
        "populations",
        "mfpt",
    )


@dataclass(frozen=True)
class MsmRunConfig:
    schema_version: int
    run_name: str
    workdir: Path
    root: Path
    seed: int
    system: SystemConfig
    engine: EngineConfig
    input: InputConfig
    features: Tuple[FeatureBlockConfig, ...]
    decomposition: DecompositionConfig
    cluster: ClusterConfig
    msm: MsmConfig
    validate: ValidateConfig
    macro: MacroConfig
    tpt: Optional[TptConfig]
    report: ReportConfig


# ---------------------------------------------------------------------------
# Small structural helpers (all collect into ``errors``)
# ---------------------------------------------------------------------------


def _unknown_keys(mapping: Any, allowed: frozenset, context: str, errors: List[str]) -> None:
    if not isinstance(mapping, dict):
        return
    for key in mapping:
        if key not in allowed:
            errors.append("{}: unknown key {!r}".format(context, key))


def _as_mapping(raw: Any, context: str, errors: List[str]) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append("{} must be a mapping".format(context))
        return {}
    return raw


def _as_str(value: Any, what: str, errors: List[str], default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        errors.append("{} must be a string (got {!r})".format(what, value))
        return default
    return value


def _required_str(mapping: dict, key: str, context: str, errors: List[str]) -> str:
    if key not in mapping or mapping[key] is None:
        errors.append("{}.{}: missing required value".format(context, key))
        return ""
    return _as_str(mapping[key], "{}.{}".format(context, key), errors)


def _as_int(value: Any, what: str, errors: List[str], default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        errors.append("{} must be an integer (got {!r})".format(what, value))
        return default


def _required_int(mapping: dict, key: str, context: str, errors: List[str]) -> int:
    if key not in mapping or mapping[key] is None:
        errors.append("{}.{}: missing required value".format(context, key))
        return 0
    return _as_int(mapping[key], "{}.{}".format(context, key), errors)


def _as_float(value: Any, what: str, errors: List[str], default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        errors.append("{} must be a number (got {!r})".format(what, value))
        return default


def _as_bool(value: Any, what: str, errors: List[str], default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    errors.append("{} must be true or false (got {!r})".format(what, value))
    return default


def _optional_str(value: Any, what: str, errors: List[str]) -> Optional[str]:
    if value is None:
        return None
    return _as_str(value, what, errors)


def _optional_int(value: Any, what: str, errors: List[str]) -> Optional[int]:
    if value is None:
        return None
    return _as_int(value, what, errors)


def _optional_float(value: Any, what: str, errors: List[str]) -> Optional[float]:
    if value is None:
        return None
    return _as_float(value, what, errors)


def _as_int_tuple(value: Any, what: str, errors: List[str], default: Tuple[int, ...] = ()) -> Tuple[int, ...]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        errors.append("{} must be a list of integers (got {!r})".format(what, value))
        return default
    return tuple(
        _as_int(item, "{}[{}]".format(what, index), errors)
        for index, item in enumerate(value)
    )


def _as_float_tuple(
    value: Any, what: str, errors: List[str], default: Tuple[float, ...] = ()
) -> Tuple[float, ...]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        errors.append("{} must be a list of numbers (got {!r})".format(what, value))
        return default
    return tuple(
        _as_float(item, "{}[{}]".format(what, index), errors)
        for index, item in enumerate(value)
    )


def _as_str_tuple(value: Any, what: str, errors: List[str], default: Tuple[str, ...] = ()) -> Tuple[str, ...]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        errors.append("{} must be a list of strings (got {!r})".format(what, value))
        return default
    return tuple(
        _as_str(item, "{}[{}]".format(what, index), errors)
        for index, item in enumerate(value)
    )


def _resolve(root: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else root / p


def _check_enum(
    value: str, allowed: frozenset, what: str, errors: List[str]
) -> None:
    if value not in allowed:
        errors.append(
            "{} must be one of {} (got {!r})".format(
                what, ", ".join(sorted(allowed)), value
            )
        )


# ---------------------------------------------------------------------------
# Section parsers
# ---------------------------------------------------------------------------


def _parse_system(raw: Any, errors: List[str]) -> SystemConfig:
    m = _as_mapping(raw, "system", errors)
    _unknown_keys(m, frozenset({"temperature_K"}), "system", errors)
    return SystemConfig(
        temperature_K=_as_float(
            m.get("temperature_K", 310.0), "system.temperature_K", errors, default=310.0
        )
    )


def _parse_engine(raw: Any, errors: List[str]) -> EngineConfig:
    m = _as_mapping(raw, "engine", errors)
    _unknown_keys(m, frozenset({"name", "python"}), "engine", errors)
    name = _as_str(m.get("name", "deeptime"), "engine.name", errors, default="deeptime")
    _check_enum(name, _ENGINE_NAMES, "engine.name", errors)
    return EngineConfig(
        name=name,
        python=_optional_str(m.get("python"), "engine.python", errors),
    )


def _parse_input(raw: Any, root: Path, errors: List[str]) -> InputConfig:
    m = _as_mapping(raw, "input", errors)
    _unknown_keys(m, _INPUT_KEYS, "input", errors)

    topology_raw = _required_str(m, "topology", "input", errors)
    suffix = Path(topology_raw).suffix.lower()
    if topology_raw and suffix not in _TOPOLOGY_SUFFIXES:
        errors.append(
            "input.topology: unsupported topology suffix {!r} for {!r}; mdtraj "
            "cannot read this format -- convert it to a structure file such as "
            "02_topology/conf.gro (.gro, .pdb, .psf, .prmtop, .h5)".format(
                suffix or "<none>", topology_raw
            )
        )

    raw_traj = m.get("trajectories")
    if raw_traj is None:
        errors.append("input.trajectories: missing required value")
        trajectories: Tuple[str, ...] = ()
    elif not isinstance(raw_traj, (list, tuple)):
        errors.append("input.trajectories must be a list of strings (got {!r})".format(raw_traj))
        trajectories = ()
    else:
        trajectories = tuple(
            _as_str(item, "input.trajectories[{}]".format(index), errors)
            for index, item in enumerate(raw_traj)
        )
        if not trajectories:
            errors.append("input.trajectories must not be empty")

    pbc_state = _as_str(
        m.get("pbc_state", "unknown"), "input.pbc_state", errors, default="unknown"
    )
    _check_enum(pbc_state, _PBC_STATES, "input.pbc_state", errors)

    time_unit = _as_str(
        m.get("time_unit", "auto"), "input.time_unit", errors, default="auto"
    )
    _check_enum(time_unit, _TIME_UNITS, "input.time_unit", errors)

    stride = _as_int(m.get("stride", 1), "input.stride", errors, default=1)
    if stride < 1:
        errors.append("input.stride must be >= 1 (got {})".format(stride))

    return InputConfig(
        topology=_resolve(root, topology_raw) if topology_raw else Path(""),
        trajectories=trajectories,
        pbc_state=pbc_state,
        stride=stride,
        time_unit=time_unit,
        dt_ps=_optional_float(m.get("dt_ps"), "input.dt_ps", errors),
        start_ns=_optional_float(m.get("start_ns"), "input.start_ns", errors),
        end_ns=_optional_float(m.get("end_ns"), "input.end_ns", errors),
    )


def _parse_selections(raw: Any, context: str, errors: List[str]) -> Tuple[SelectionSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        errors.append("{} must be a list of mappings".format(context))
        return ()
    selections: List[SelectionSpec] = []
    for index, item in enumerate(raw, 1):
        item_context = "{}[{}]".format(context, index)
        m = _as_mapping(item, item_context, errors)
        _unknown_keys(m, frozenset({"name", "selection"}), item_context, errors)
        selections.append(
            SelectionSpec(
                name=_required_str(m, "name", item_context, errors),
                selection=_required_str(m, "selection", item_context, errors),
            )
        )
    return tuple(selections)


def _parse_pairs(
    raw: Any, context: str, errors: List[str], allow_int: bool = False
) -> Tuple[Tuple[Union[str, int], Union[str, int]], ...]:
    """Parse ``pairs`` entries.

    ``allow_int`` is set for ``mode: explicit``, where an endpoint may be a
    literal atom index instead of a selection name.  Booleans are still
    rejected (YAML ``true``/``false`` are not atom indices).
    """

    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        errors.append("{} must be a list of two-element lists".format(context))
        return ()

    def _endpoint(value: Any, label: str) -> Union[str, int]:
        if allow_int and isinstance(value, int) and not isinstance(value, bool):
            return value
        return _as_str(value, label, errors)

    pairs: List[Tuple[Union[str, int], Union[str, int]]] = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            endpoint_kind = (
                "selection names or atom indices"
                if allow_int
                else "selection names"
            )
            errors.append(
                "{}[{}] must be a two-element list of {}".format(
                    context, index, endpoint_kind
                )
            )
            continue
        pairs.append(
            (
                _endpoint(item[0], "{}[{}][0]".format(context, index)),
                _endpoint(item[1], "{}[{}][1]".format(context, index)),
            )
        )
    return tuple(pairs)


def _parse_features(raw: Any, errors: List[str]) -> Tuple[FeatureBlockConfig, ...]:
    if raw is None:
        errors.append("features: missing required value")
        return ()
    if not isinstance(raw, (list, tuple)):
        errors.append("features must be a list of feature blocks")
        return ()
    if not raw:
        errors.append("features must contain at least one block")
        return ()

    blocks: List[FeatureBlockConfig] = []
    for index, item in enumerate(raw, 1):
        context = "features[{}]".format(index)
        m = _as_mapping(item, context, errors)
        _unknown_keys(m, _FEATURE_KEYS, context, errors)

        name = _required_str(m, "name", context, errors)
        kind = _as_str(m.get("kind", ""), context + ".kind", errors)
        _check_enum(kind, _FEATURE_KINDS, context + ".kind", errors)

        mode = _as_str(m.get("mode", "all"), context + ".mode", errors, default="all")
        _check_enum(mode, _MODES, context + ".mode", errors)

        max_pairs = _as_int(
            m.get("max_pairs", 50000), context + ".max_pairs", errors, default=50000
        )
        if max_pairs < 1:
            errors.append("{}.max_pairs must be >= 1 (got {})".format(context, max_pairs))

        blocks.append(
            FeatureBlockConfig(
                name=name,
                kind=kind,
                selections=_parse_selections(
                    m.get("selections"), context + ".selections", errors
                ),
                pairs=_parse_pairs(
                    m.get("pairs"),
                    context + ".pairs",
                    errors,
                    allow_int=(mode == "explicit"),
                ),
                mode=mode,
                max_pairs=max_pairs,
                cutoff_nm=_optional_float(
                    m.get("cutoff_nm"), context + ".cutoff_nm", errors
                ),
                scheme=_as_str(
                    m.get("scheme", "closest-heavy"),
                    context + ".scheme",
                    errors,
                    default="closest-heavy",
                ),
                type=_optional_str(m.get("type"), context + ".type", errors),
                selection=_optional_str(
                    m.get("selection"), context + ".selection", errors
                ),
                reference=_as_str(
                    m.get("reference", "frame0"),
                    context + ".reference",
                    errors,
                    default="frame0",
                ),
            )
        )
    return tuple(blocks)


def _parse_decomposition(raw: Any, errors: List[str]) -> DecompositionConfig:
    m = _as_mapping(raw, "decomposition", errors)
    _unknown_keys(m, frozenset({"method", "dim", "lag_ns"}), "decomposition", errors)
    method = _as_str(
        m.get("method", "tica"), "decomposition.method", errors, default="tica"
    )
    if method == "pca":
        # The pipeline only ever calls ``backend.tica``; advertising PCA would
        # silently run tICA.  Reject it explicitly until PCA is implemented.
        errors.append(
            'decomposition.method: only "tica" is implemented in v1 '
            '(got "pca")'
        )
    else:
        _check_enum(method, _DECOMPOSITION_METHODS, "decomposition.method", errors)
    dim = _as_int(m.get("dim", 4), "decomposition.dim", errors, default=4)
    if dim < 1:
        errors.append("decomposition.dim must be >= 1 (got {})".format(dim))
    lag_ns = _as_float(m.get("lag_ns", 20.0), "decomposition.lag_ns", errors, default=20.0)
    if lag_ns < 0:
        errors.append("decomposition.lag_ns must be >= 0 (got {})".format(lag_ns))
    return DecompositionConfig(method=method, dim=dim, lag_ns=lag_ns)


def _parse_cluster(raw: Any, errors: List[str]) -> ClusterConfig:
    m = _as_mapping(raw, "cluster", errors)
    _unknown_keys(m, frozenset({"method", "n_microstates"}), "cluster", errors)
    method = _as_str(
        m.get("method", "kcenters"), "cluster.method", errors, default="kcenters"
    )
    _check_enum(method, _CLUSTER_METHODS, "cluster.method", errors)
    n_microstates = _as_int(
        m.get("n_microstates", 500), "cluster.n_microstates", errors, default=500
    )
    if n_microstates < 1:
        errors.append(
            "cluster.n_microstates must be >= 1 (got {})".format(n_microstates)
        )
    return ClusterConfig(method=method, n_microstates=n_microstates)


def _parse_msm(raw: Any, errors: List[str]) -> MsmConfig:
    m = _as_mapping(raw, "msm", errors)
    _unknown_keys(m, frozenset({"lag_ns", "reversible", "connectivity"}), "msm", errors)
    lag_ns = _as_float(m.get("lag_ns", 20.0), "msm.lag_ns", errors, default=20.0)
    if lag_ns < 0:
        errors.append("msm.lag_ns must be >= 0 (got {})".format(lag_ns))
    connectivity = _as_str(
        m.get("connectivity", "largest"), "msm.connectivity", errors, default="largest"
    )
    _check_enum(connectivity, _CONNECTIVITIES, "msm.connectivity", errors)
    return MsmConfig(
        lag_ns=lag_ns,
        reversible=_as_bool(m.get("reversible", True), "msm.reversible", errors, default=True),
        connectivity=connectivity,
    )


def _parse_validate(raw: Any, errors: List[str]) -> ValidateConfig:
    m = _as_mapping(raw, "validate", errors)
    _unknown_keys(m, _VALIDATE_KEYS, "validate", errors)
    defaults = ValidateConfig()
    return ValidateConfig(
        lag_grid_ns=_as_float_tuple(
            m.get("lag_grid_ns", defaults.lag_grid_ns),
            "validate.lag_grid_ns",
            errors,
            default=defaults.lag_grid_ns,
        ),
        dim_grid=_as_int_tuple(
            m.get("dim_grid", defaults.dim_grid),
            "validate.dim_grid",
            errors,
            default=defaults.dim_grid,
        ),
        microstate_grid=_as_int_tuple(
            m.get("microstate_grid", defaults.microstate_grid),
            "validate.microstate_grid",
            errors,
            default=defaults.microstate_grid,
        ),
        gmrq_folds=_as_int(
            m.get("gmrq_folds", defaults.gmrq_folds),
            "validate.gmrq_folds",
            errors,
            default=defaults.gmrq_folds,
        ),
        gmrq_train_fraction=_as_float(
            m.get("gmrq_train_fraction", defaults.gmrq_train_fraction),
            "validate.gmrq_train_fraction",
            errors,
            default=defaults.gmrq_train_fraction,
        ),
        gmrq_score_dim=_as_int(
            m.get("gmrq_score_dim", defaults.gmrq_score_dim),
            "validate.gmrq_score_dim",
            errors,
            default=defaults.gmrq_score_dim,
        ),
        ck_lags=_as_int_tuple(
            m.get("ck_lags", defaults.ck_lags),
            "validate.ck_lags",
            errors,
            default=defaults.ck_lags,
        ),
        bootstrap=_as_int(
            m.get("bootstrap", defaults.bootstrap),
            "validate.bootstrap",
            errors,
            default=defaults.bootstrap,
        ),
    )


def _parse_macro(raw: Any, errors: List[str]) -> MacroConfig:
    m = _as_mapping(raw, "macro", errors)
    _unknown_keys(m, frozenset({"method", "n_macrostates"}), "macro", errors)
    defaults = MacroConfig()
    method = _as_str(
        m.get("method", defaults.method), "macro.method", errors, default=defaults.method
    )
    _check_enum(method, _MACRO_METHODS, "macro.method", errors)
    return MacroConfig(
        method=method,
        # Absent -> schema default; an explicit ``null`` stays None so TPT can
        # still reject it when ``macro.n_macrostates`` was intentionally unset.
        n_macrostates=_optional_int(
            m.get("n_macrostates", defaults.n_macrostates),
            "macro.n_macrostates",
            errors,
        ),
    )


def _parse_tpt(raw: Any, errors: List[str]) -> Optional[TptConfig]:
    if raw is None:
        return None
    m = _as_mapping(raw, "tpt", errors)
    _unknown_keys(m, frozenset({"source", "sink"}), "tpt", errors)
    return TptConfig(
        source=_required_int(m, "source", "tpt", errors),
        sink=_required_int(m, "sink", "tpt", errors),
    )


def _parse_report(raw: Any, errors: List[str]) -> ReportConfig:
    m = _as_mapping(raw, "report", errors)
    _unknown_keys(m, frozenset({"formats", "figures"}), "report", errors)
    defaults = ReportConfig()
    formats = _as_str_tuple(
        m.get("formats", defaults.formats),
        "report.formats",
        errors,
        default=defaults.formats,
    )
    for value in formats:
        if value != "md":
            errors.append(
                "report.formats: only \"md\" is implemented in v1 (got {!r})".format(
                    value
                )
            )
    return ReportConfig(
        formats=formats,
        figures=_as_str_tuple(
            m.get("figures", defaults.figures),
            "report.figures",
            errors,
            default=defaults.figures,
        ),
    )


# ---------------------------------------------------------------------------
# Cross-section validation
# ---------------------------------------------------------------------------


def _validate_tpt(
    tpt: Optional[TptConfig], macro: MacroConfig, errors: List[str]
) -> None:
    if tpt is None:
        return
    if macro.n_macrostates is None:
        errors.append(
            "tpt requires macro.n_macrostates to be set explicitly"
        )
        return
    n = macro.n_macrostates
    if not 0 <= tpt.source < n:
        errors.append(
            "tpt.source must satisfy 0 <= source < macro.n_macrostates "
            "({}) (got {})".format(n, tpt.source)
        )
    if not 0 <= tpt.sink < n:
        errors.append(
            "tpt.sink must satisfy 0 <= sink < macro.n_macrostates "
            "({}) (got {})".format(n, tpt.sink)
        )
    if tpt.source == tpt.sink:
        errors.append("tpt.source and tpt.sink must differ (both {})".format(tpt.source))


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def load_config(path: Path) -> MsmRunConfig:
    """Load and validate ``msm.yaml``, returning an immutable :class:`MsmRunConfig`.

    All problems found are reported together in a single :class:`ConfigError`.
    """

    if yaml is None:
        raise ConfigError(
            "PyYAML is required to load msm.yaml",
            hint="pip install PyYAML",
        )

    source_path = Path(path)
    try:
        text = source_path.read_text()
    except OSError as exc:
        raise ConfigError("{}: cannot read configuration: {}".format(source_path, exc))

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError("{}: invalid YAML: {}".format(source_path, exc))

    if not isinstance(raw, dict):
        raise ConfigError(
            "{}: top-level YAML document must be a mapping".format(source_path)
        )

    errors: List[str] = []

    _unknown_keys(raw, _ROOT_KEYS, "msm.yaml", errors)

    schema_version = raw.get("schema_version")
    if schema_version != 1:
        errors.append(
            "schema_version must be 1 (got {!r})".format(schema_version)
        )

    run_name = raw.get("run_name")
    if not isinstance(run_name, str) or not run_name.strip():
        errors.append("run_name must be a non-empty string")
        run_name = str(run_name) if run_name is not None else ""

    seed = _as_int(raw.get("seed", 0), "seed", errors, default=0)

    workdir_raw = raw.get("workdir", ".")
    if not isinstance(workdir_raw, str) or not workdir_raw:
        errors.append("workdir must be a non-empty string")
        workdir_raw = "."
    root = (source_path.parent / workdir_raw).resolve()
    workdir = Path(workdir_raw)

    system = _parse_system(raw.get("system"), errors)
    engine = _parse_engine(raw.get("engine"), errors)
    input_cfg = _parse_input(raw.get("input"), root, errors)
    features = _parse_features(raw.get("features"), errors)
    decomposition = _parse_decomposition(raw.get("decomposition"), errors)
    cluster = _parse_cluster(raw.get("cluster"), errors)
    msm = _parse_msm(raw.get("msm"), errors)
    validate = _parse_validate(raw.get("validate"), errors)
    macro = _parse_macro(raw.get("macro"), errors)
    tpt = _parse_tpt(raw.get("tpt"), errors)
    report = _parse_report(raw.get("report"), errors)

    _validate_tpt(tpt, macro, errors)

    if errors:
        raise ConfigError(
            "{}: invalid msm configuration:\n{}".format(
                source_path, "\n".join("  - " + error for error in errors)
            )
        )

    return MsmRunConfig(
        schema_version=schema_version,
        run_name=run_name,
        workdir=workdir,
        root=root,
        seed=seed,
        system=system,
        engine=engine,
        input=input_cfg,
        features=features,
        decomposition=decomposition,
        cluster=cluster,
        msm=msm,
        validate=validate,
        macro=macro,
        tpt=tpt,
        report=report,
    )


#: Packaged template written by ``write_template``.
_TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "msm.yaml"


def write_template(path: Path, force: bool = False) -> None:
    """Write the packaged ``msm.yaml`` template to ``path`` verbatim.

    Refuses to clobber an existing file unless ``force`` is true; creates the
    parent directory when needed.
    """

    path = Path(path)
    if path.exists() and not force:
        raise ConfigError(
            "refusing to overwrite existing file: {}".format(path),
            hint="pass --force to overwrite",
        )
    try:
        text = _TEMPLATE_PATH.read_text()
    except OSError as exc:
        raise ConfigError(
            "packaged msm.yaml template is missing: {}".format(_TEMPLATE_PATH)
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)

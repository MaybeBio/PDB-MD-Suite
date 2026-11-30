"""``report`` stage: render figures and the Markdown run summary.

The stage consumes every upstream artifact and writes below ``<root>/report``:

* ``report.md`` -- the run summary, with the fixed sections listed in
  :data:`REQUIRED_HEADINGS`.
* ``<figure>.png`` -- one PNG for each name in ``cfg.report.figures`` that
  applies.  ``flux``/``mfpt`` are skipped when no ``tpt`` section is
  configured, and the two tICA-based figures are skipped when
  ``decomposition.dim < 2``.

Only the Markdown run summary is mandatory for reproducibility; figures are
best-effort per the configured list.  matplotlib is imported lazily through
:mod:`pdb_md.msm.report`, so ``pdb-md msm --help`` and ``verify`` never need
the optional plotting dependency.
"""

import json
import platform
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from ..config import MsmRunConfig
from ..errors import BackendError, PreflightError
from ..state import file_fingerprint, hash_or_missing, sha256_parts
from .. import report as figures

#: Headings every ``report.md`` must contain, in order.
REQUIRED_HEADINGS = (
    "## Run summary",
    "## Engine",
    "## Inputs",
    "## Features",
    "## Model",
    "## Validation",
    "## Macrostates",
    "## Kinetics",
    "## Figures",
    "## Reproducibility",
)

#: Every figure name the stage knows how to draw.
KNOWN_FIGURES = (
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

#: Figures that read the ``tpt/`` artifacts and are skipped without TPT.
_TPT_FIGURES = frozenset({"flux", "mfpt"})

#: Figures that need at least two tICA components.
_TWO_COMPONENT_FIGURES = frozenset({"tica_projection", "fes"})

#: A PNG smaller than this is treated as a failed render.
_MIN_FIGURE_BYTES = 1024

#: Marker written into ``report.md`` when matplotlib is unavailable.
_FIGURES_SKIPPED_NOTE = "figures skipped: matplotlib not installed"


def selected_figures(cfg: MsmRunConfig) -> List[str]:
    """Return the configured figure names that this run can actually draw."""

    names: List[str] = []
    for name in cfg.report.figures:
        if name not in KNOWN_FIGURES or name in names:
            continue
        if name in _TPT_FIGURES and cfg.tpt is None:
            continue
        if name in _TWO_COMPONENT_FIGURES and int(cfg.decomposition.dim) < 2:
            continue
        names.append(name)
    return names


def _load_json(path: Path) -> Dict[str, Any]:
    """Load a JSON artifact, reporting a missing/corrupt file as PreflightError."""

    path = Path(path)
    if not path.is_file():
        raise PreflightError("report input artifact missing: {}".format(path))
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise PreflightError(
            "{} is not valid JSON: {}".format(path, exc)
        ) from exc


def _load_npy(path: Path, allow_pickle: bool = False) -> np.ndarray:
    """Load a numpy artifact, reporting a missing file as PreflightError."""

    path = Path(path)
    if not path.is_file():
        raise PreflightError("report input artifact missing: {}".format(path))
    return np.load(path, allow_pickle=allow_pickle)


def _tool_versions() -> Dict[str, Optional[str]]:
    """Return the installed distribution versions of the toolchain.

    Uses :mod:`importlib.metadata` only, so no optional package is imported.
    """

    import importlib.metadata as metadata

    versions: Dict[str, Optional[str]] = {}
    for name in (
        "pdb-md",
        "numpy",
        "mdtraj",
        "deeptime",
        "matplotlib",
        "PyYAML",
    ):
        try:
            versions[name] = metadata.version(name)
        except Exception:
            versions[name] = None
    versions["python"] = platform.python_version()
    return versions


class ReportStage:
    """Render the configured figures and the Markdown run summary."""

    key = "report"
    deps = ("build", "validate", "macro")

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        report_root = Path(root) / "report"
        paths = [report_root / "report.md"]
        if figures.matplotlib_available():
            paths.extend(
                report_root / "{}.png".format(name)
                for name in selected_figures(cfg)
            )
        return paths

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        root = Path(root)
        tpt_config = None if cfg.tpt is None else asdict(cfg.tpt)
        parts = [
            sha256_parts(
                [
                    asdict(cfg.report),
                    asdict(cfg.decomposition),
                    float(cfg.system.temperature_K),
                    int(cfg.seed),
                    tpt_config,
                ]
            )
        ]
        for relative in (
            "features/manifest.json",
            "features/time_meta.json",
            "tica/projection.npy",
            "cluster/dtrajs.npy",
            "msm/counts.npy",
            "msm/tpm.npy",
            "msm/eigenvalues.npy",
            "msm/its.csv",
            "msm/state_map.npy",
            "msm/centers.npy",
            "msm/meta.json",
            "validate/gmrq.csv",
            "validate/ck.csv",
            "validate/selection.json",
            "macro/meta.json",
            "macro/memberships.npy",
            "macro/coarse_tpm.npy",
            "macro/stationary.npy",
            "tpt/fluxes.csv",
            "tpt/mfpt.npy",
            "tpt/meta.json",
            "tpt/pathways.json",
        ):
            parts.append(
                hash_or_missing(root / relative, root, hash_fn=file_fingerprint)
            )
        return sha256_parts(parts)

    # -- run --------------------------------------------------------------

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)
        report_root = root / "report"
        report_root.mkdir(parents=True, exist_ok=True)

        generated = selected_figures(cfg)
        figures_skipped = False
        try:
            # Fail early and cleanly when the plotting dependency is absent:
            # the Markdown summary is still mandatory and must be written.
            figures._require_matplotlib()
        except BackendError:
            figures_skipped = True
            generated = []
        else:
            for name in generated:
                figure = self._build_figure(name, cfg, root)
                try:
                    figure.savefig(
                        report_root / "{}.png".format(name),
                        dpi=150,
                        bbox_inches="tight",
                    )
                finally:
                    figures.close_figure(figure)

        text = self._render_markdown(
            cfg, root, generated, ctx.state, figures_skipped=figures_skipped
        )
        (report_root / "report.md").write_text(text + "\n")

    def _build_figure(self, name: str, cfg: MsmRunConfig, root: Path) -> Any:
        if name == "its":
            lag_ns, timescales = figures.read_its_csv(root / "msm" / "its.csv")
            return figures.figure_its(lag_ns, timescales)
        if name == "gmrq":
            dims, n_states, scores = figures.read_gmrq_csv(
                root / "validate" / "gmrq.csv"
            )
            return figures.figure_gmrq(dims, n_states, scores)
        if name == "ck":
            msm_prob, md_prob = figures.read_ck_csv(
                root / "validate" / "ck.csv"
            )
            return figures.figure_ck(msm_prob, md_prob)
        if name == "tica_projection":
            projection = _load_npy(root / "tica" / "projection.npy")
            time_meta = _load_json(root / "features" / "time_meta.json")
            return figures.figure_tica_projection(
                projection, time_meta["frames_per_traj"]
            )
        if name == "fes":
            projection = _load_npy(root / "tica" / "projection.npy")
            dtrajs = _load_npy(
                root / "cluster" / "dtrajs.npy", allow_pickle=True
            )
            memberships = _load_npy(root / "macro" / "memberships.npy")
            stationary = _load_npy(root / "macro" / "stationary.npy")
            state_map = _load_npy(root / "msm" / "state_map.npy")
            return figures.figure_fes(
                projection,
                dtrajs,
                memberships,
                stationary,
                float(cfg.system.temperature_K),
                state_map=state_map,
            )
        if name == "network":
            coarse_tpm = _load_npy(root / "macro" / "coarse_tpm.npy")
            stationary = _load_npy(root / "macro" / "stationary.npy")
            return figures.figure_network(coarse_tpm, stationary)
        if name == "populations":
            stationary = _load_npy(root / "macro" / "stationary.npy")
            return figures.figure_populations(stationary)
        if name == "flux":
            origins, targets, fluxes = figures.read_flux_csv(
                root / "tpt" / "fluxes.csv"
            )
            return figures.figure_flux(origins, targets, fluxes)
        if name == "mfpt":
            mfpt = _load_npy(root / "tpt" / "mfpt.npy")
            return figures.figure_mfpt(mfpt)
        raise PreflightError("unknown report figure {!r}".format(name))

    # -- markdown ---------------------------------------------------------

    def _effective_config_hash(self, cfg: MsmRunConfig, state: Any) -> str:
        if state is not None and getattr(state, "config_hash", ""):
            return state.config_hash
        payload = asdict(cfg)
        payload.pop("root", None)
        payload.pop("workdir", None)
        return sha256_parts([payload])

    def _render_markdown(
        self,
        cfg: MsmRunConfig,
        root: Path,
        generated: Sequence[str],
        state: Any,
        figures_skipped: bool = False,
    ) -> str:
        root = Path(root)
        time_meta = _load_json(root / "features" / "time_meta.json")
        manifest = _load_json(root / "features" / "manifest.json")
        tica_meta = _load_json(root / "tica" / "meta.json")
        cluster_meta = _load_json(root / "cluster" / "meta.json")
        msm_meta = _load_json(root / "msm" / "meta.json")
        macro_meta = _load_json(root / "macro" / "meta.json")
        selection = _load_json(root / "validate" / "selection.json")
        stationary = _load_npy(root / "macro" / "stationary.npy")
        versions = _tool_versions()

        frames_per_traj = [int(count) for count in time_meta["frames_per_traj"]]
        total_frames = int(sum(frames_per_traj))
        lines: List[str] = []
        lines.append("# MSM report — {}".format(cfg.run_name))
        lines.append("")

        # -- Run summary --------------------------------------------------
        lines.append("## Run summary")
        lines.append("")
        lines.append("- run name: `{}`".format(cfg.run_name))
        lines.append("- seed: `{}`".format(int(cfg.seed)))
        lines.append("- workdir: `{}`".format(cfg.workdir))
        lines.append(
            "- temperature: {:.2f} K".format(float(cfg.system.temperature_K))
        )
        lines.append(
            "- trajectories: {} ({} frames, {:.4g} ns)".format(
                len(frames_per_traj), total_frames, float(time_meta["total_ns"])
            )
        )
        lines.append("")

        # -- Engine -------------------------------------------------------
        lines.append("## Engine")
        lines.append("")
        lines.append("- configured engine: `{}`".format(cfg.engine.name))
        if cfg.engine.python:
            lines.append("- engine interpreter: `{}`".format(cfg.engine.python))
        lines.append(
            "- backend: `{}` {}".format(
                msm_meta.get("backend"),
                msm_meta.get("backend_version") or "",
            ).rstrip()
        )
        if state is not None and getattr(state, "tools", None):
            for name, info in sorted(state.tools.items()):
                lines.append(
                    "- {}: {} (version {})".format(
                        name,
                        "available" if info.get("available") else "missing",
                        info.get("version") or "unknown",
                    )
                )
        lines.append("- python: {}".format(versions.get("python")))
        lines.append("")

        # -- Inputs -------------------------------------------------------
        lines.append("## Inputs")
        lines.append("")
        lines.append("- topology: `{}`".format(cfg.input.topology))
        lines.append(
            "- trajectory patterns: {}".format(
                ", ".join("`{}`".format(pattern) for pattern in cfg.input.trajectories)
            )
        )
        lines.append("- pbc_state: `{}`".format(cfg.input.pbc_state))
        lines.append("- stride: {}".format(int(cfg.input.stride)))
        lines.append(
            "- frame spacing: {:.6g} ps (effective {:.6g} ps)".format(
                float(time_meta["dt_ps"]), float(time_meta["dt_ps_effective"])
            )
        )
        lines.append("- frames per trajectory: {}".format(frames_per_traj))
        lines.append("")

        # -- Features -----------------------------------------------------
        lines.append("## Features")
        lines.append("")
        for block in manifest.get("blocks", []):
            lines.append(
                "- `{}` ({}): {} features (columns {}..{})".format(
                    block.get("name"),
                    block.get("kind"),
                    int(block.get("n_features", 0)),
                    int(block.get("start", 0)),
                    int(block.get("stop", 0)),
                )
            )
        lines.append(
            "- total feature columns: {}".format(int(manifest.get("n_features", 0)))
        )
        lines.append("")

        # -- Model --------------------------------------------------------
        lines.append("## Model")
        lines.append("")
        lines.append(
            "- decomposition: {} dim={} lag={} ns".format(
                tica_meta.get("method", cfg.decomposition.method),
                int(tica_meta.get("dim", cfg.decomposition.dim)),
                float(tica_meta.get("lag_ns", cfg.decomposition.lag_ns)),
            )
        )
        lines.append(
            "- clustering: {} ({} requested microstates)".format(
                cluster_meta.get("method", cfg.cluster.method),
                int(cluster_meta.get("n_microstates", cfg.cluster.n_microstates)),
            )
        )
        lines.append(
            "- MSM: lag={} ns, reversible={}, connectivity={}".format(
                float(msm_meta.get("lag_ns", cfg.msm.lag_ns)),
                bool(cfg.msm.reversible),
                msm_meta.get("connectivity", cfg.msm.connectivity),
            )
        )
        n_full = int(msm_meta.get("n_states_full", 0))
        n_connected = int(msm_meta.get("n_states_connected", n_full))
        dropped = n_full - n_connected
        percent = (100.0 * dropped / n_full) if n_full else 0.0
        lines.append(
            "- microstates: {} connected of {} ({} dropped, {:.1f}%)".format(
                n_connected, n_full, dropped, percent
            )
        )
        if msm_meta.get("dropped_states"):
            lines.append(
                "- dropped state indices: {}".format(
                    ", ".join(str(int(state)) for state in msm_meta["dropped_states"])
                )
            )
        lines.append(
            "- macrostates: {} ({}; auto-estimated={})".format(
                int(macro_meta.get("n_macrostates", stationary.shape[0])),
                macro_meta.get("method", cfg.macro.method),
                bool(macro_meta.get("auto_estimated", False)),
            )
        )
        lines.append("")

        # -- Validation ---------------------------------------------------
        lines.append("## Validation")
        lines.append("")
        recommended = selection.get("recommended", {})
        criteria = selection.get("criteria", {})
        lines.append(
            "- recommended grid point: dim={}, n_microstates={}, lag={} ns".format(
                recommended.get("dim"),
                recommended.get("n_microstates"),
                recommended.get("lag_ns"),
            )
        )
        lines.append(
            "- grid points evaluated: {}".format(
                int(criteria.get("n_grid_evaluated", 0))
            )
        )
        median = criteria.get("median_gmrq")
        if median is not None:
            lines.append("- median GMRQ at the recommendation: {:.4g}".format(float(median)))
        ck = criteria.get("ck", {})
        if isinstance(ck, dict) and ck:
            lines.append(
                "- C-K metastable sets: {} used / {} requested ({})".format(
                    ck.get("used_n_metastable"),
                    ck.get("requested_n_metastable"),
                    ck.get("status"),
                )
            )
        lines.append("")

        # -- Macrostates --------------------------------------------------
        lines.append("## Macrostates")
        lines.append("")
        if stationary.size:
            lines.append("| macrostate | stationary probability |")
            lines.append("|---|---|")
            for index, value in enumerate(np.asarray(stationary, dtype=float)):
                lines.append("| M{} | {:.6g} |".format(index, float(value)))
        else:
            lines.append("- no macrostate stationary distribution")
        lines.append("")

        # -- Kinetics -----------------------------------------------------
        lines.append("## Kinetics")
        lines.append("")
        if cfg.tpt is None:
            lines.append(
                "- TPT is disabled (no `tpt` section configured); flux and "
                "MFPT analyses are skipped."
            )
        else:
            tpt_meta = _load_json(root / "tpt" / "meta.json")
            lines.append(
                "- TPT source: M{}; sink: M{}".format(
                    int(tpt_meta.get("source", cfg.tpt.source)),
                    int(tpt_meta.get("sink", cfg.tpt.sink)),
                )
            )
            lines.append(
                "- total reactive flux: {:.6g}".format(
                    float(tpt_meta.get("total_flux", 0.0))
                )
            )
            lines.append(
                "- dominant pathways: {}".format(
                    int(tpt_meta.get("n_pathways", 0))
                )
            )
        lines.append("")

        # -- Figures ------------------------------------------------------
        lines.append("## Figures")
        lines.append("")
        if figures_skipped:
            lines.append("- " + _FIGURES_SKIPPED_NOTE)
            lines.append("")
        elif generated:
            for name in generated:
                lines.append("![{}]({}.png)".format(name, name))
                lines.append("")
        else:
            lines.append("- no figures were requested or applicable")
            lines.append("")

        # -- Reproducibility ----------------------------------------------
        lines.append("## Reproducibility")
        lines.append("")
        lines.append(
            "- config hash: `{}`".format(
                self._effective_config_hash(cfg, state)
            )
        )
        lines.append("- seed: `{}`".format(int(cfg.seed)))
        lines.append(
            "- tool versions: {}".format(
                ", ".join(
                    "{}={}".format(name, version or "unknown")
                    for name, version in versions.items()
                )
            )
        )
        lines.append(
            "- platform: {} {}".format(platform.system(), platform.release())
        )
        lines.append("")
        return "\n".join(lines)

    # -- verification ------------------------------------------------------

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        root = Path(root)
        report_root = root / "report"
        report_md = report_root / "report.md"
        if not report_md.is_file():
            raise PreflightError(
                "report artifact missing: {}".format(report_md)
            )

        text = report_md.read_text()
        for heading in REQUIRED_HEADINGS:
            if heading not in text:
                raise PreflightError(
                    "report.md is missing the required heading {!r}".format(
                        heading
                    )
                )

        if _FIGURES_SKIPPED_NOTE in text:
            # matplotlib was unavailable: the Markdown summary is complete and
            # no PNGs are expected.
            return

        for name in selected_figures(cfg):
            path = report_root / "{}.png".format(name)
            if not path.is_file():
                raise PreflightError(
                    "report figure missing: {}".format(path)
                )
            if path.stat().st_size <= _MIN_FIGURE_BYTES:
                raise PreflightError(
                    "report figure looks empty ({} bytes): {}".format(
                        path.stat().st_size, path
                    )
                )

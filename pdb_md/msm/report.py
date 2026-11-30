"""Figure builders for the ``report`` stage.

Every public ``figure_*`` function takes already-loaded artifacts (numpy
arrays / plain sequences) and returns a matplotlib ``Figure``; the stage
module is responsible for loading files and saving PNGs.  matplotlib is an
optional dependency of the ``msm`` extra, so it is imported lazily *inside*
each function (never at module import time) and a missing install raises
:class:`~pdb_md.msm.errors.BackendError` with the install hint.

The free-energy landscape uses the unbiased microstate weights documented in
the design spec: each frame contributes

    w(frame) = sum_m memberships[microstate(frame), m] * pi_coarse[m]

to a histogram on the first two tICA components, and ``F = -kT ln P`` with
``k = 0.00831446261815324`` kJ/mol/K.
"""

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .errors import BackendError, PreflightError

#: Boltzmann constant in kJ/mol/K, as fixed by the design spec.
BOLTZMANN_KJ_PER_MOL_K = 0.00831446261815324

#: Matplotlib install hint shared by every figure builder.
_INSTALL_HINT = 'pip install "pdb-md[msm]"'


def _require_matplotlib() -> Any:
    """Import and configure matplotlib, or raise :class:`BackendError`.

    ``matplotlib.use("Agg")`` must be called before ``pyplot`` is imported so
    the report never needs a display.  Kept inside functions so importing this
    module (and therefore the stage/CLI) never imports matplotlib.
    """

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise BackendError(
            "matplotlib is required to render MSM report figures",
            hint=_INSTALL_HINT,
        ) from exc
    return plt


def matplotlib_available() -> bool:
    """Return whether matplotlib can be found without importing it.

    The report stage uses this to avoid recording PNG artifacts that a
    matplotlib-free run will never produce (which would force a needless rerun
    every invocation).
    """

    try:
        import importlib.util

        return importlib.util.find_spec("matplotlib") is not None
    except (ImportError, AttributeError, ValueError):  # pragma: no cover
        return False


def close_figure(figure: Any) -> None:
    """Close a figure returned by a builder (releases matplotlib state)."""

    plt = _require_matplotlib()
    plt.close(figure)


# ---------------------------------------------------------------------------
# CSV loaders (plain ``csv``; no pandas dependency)
# ---------------------------------------------------------------------------


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def read_its_csv(path: Path) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(lag_ns, timescales_ns)`` from ``msm/its.csv``.

    ``timescales_ns`` has shape ``(n_lags, n_timescales)``; missing/NaN cells
    become NaN.  A header-only file yields ``(empty, (0, 0))``.
    """

    with open(Path(path), newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        return np.zeros((0,), dtype=float), np.zeros((0, 0), dtype=float)

    lag = np.asarray([_to_float(row.get("lag_ns")) for row in rows], dtype=float)
    columns = [
        key for key in rows[0] if key and key.startswith("timescale_ns_")
    ]
    columns.sort(key=lambda key: int(key.rsplit("_", 1)[1]))
    timescales = np.asarray(
        [[_to_float(row.get(column)) for column in columns] for row in rows],
        dtype=float,
    )
    return lag, timescales


def read_gmrq_csv(
    path: Path,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(dim, n_microstates, score)`` columns from ``validate/gmrq.csv``."""

    with open(Path(path), newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        empty = np.zeros((0,), dtype=float)
        return empty.copy(), empty.copy(), empty.copy()
    return (
        np.asarray([_to_float(row.get("dim")) for row in rows], dtype=float),
        np.asarray(
            [_to_float(row.get("n_microstates")) for row in rows], dtype=float
        ),
        np.asarray([_to_float(row.get("score")) for row in rows], dtype=float),
    )


def read_ck_csv(path: Path) -> Tuple[np.ndarray, np.ndarray]:
    """Return ``(msm_prob, md_prob)`` from ``validate/ck.csv``."""

    with open(Path(path), newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        empty = np.zeros((0,), dtype=float)
        return empty.copy(), empty.copy()
    return (
        np.asarray([_to_float(row.get("msm_prob")) for row in rows], dtype=float),
        np.asarray([_to_float(row.get("md_prob")) for row in rows], dtype=float),
    )


def read_flux_csv(path: Path) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(from, to, flux)`` from ``tpt/fluxes.csv``."""

    with open(Path(path), newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        empty = np.zeros((0,), dtype=float)
        return empty.copy(), empty.copy(), empty.copy()
    return (
        np.asarray([_to_float(row.get("from")) for row in rows], dtype=int),
        np.asarray([_to_float(row.get("to")) for row in rows], dtype=int),
        np.asarray([_to_float(row.get("flux")) for row in rows], dtype=float),
    )


# ---------------------------------------------------------------------------
# Figure builders
# ---------------------------------------------------------------------------


def _empty_axis(ax: Any, message: str) -> None:
    ax.text(0.5, 0.5, message, ha="center", va="center", transform=ax.transAxes)
    ax.set_axis_off()


def figure_its(lag_ns: Sequence[float], timescales_ns: np.ndarray) -> Any:
    """Implied timescales vs lag on a logarithmic y axis."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    lag = np.asarray(lag_ns, dtype=float)
    timescales = np.asarray(timescales_ns, dtype=float)
    if lag.size == 0 or timescales.size == 0:
        _empty_axis(ax, "no implied-timescale data")
        return fig

    for index in range(timescales.shape[1]):
        ax.plot(
            lag,
            timescales[:, index],
            marker="o",
            linewidth=1.0,
            label="ITS {}".format(index + 1),
        )
    ax.set_yscale("log")
    ax.set_xlabel("lag (ns)")
    ax.set_ylabel("implied timescale (ns)")
    ax.set_title("Implied timescales")
    if timescales.shape[1] <= 10:
        ax.legend(fontsize="small")
    fig.tight_layout()
    return fig


def figure_gmrq(
    dims: Sequence[float],
    n_microstates: Sequence[float],
    scores: Sequence[float],
) -> Any:
    """GMRQ score distribution grouped by ``(dim, n_microstates)``."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(6.0, 4.0))

    groups: "Dict[Tuple[int, int], List[float]]" = {}
    for dim, n_states, score in zip(dims, n_microstates, scores):
        if not (np.isfinite(dim) and np.isfinite(n_states) and np.isfinite(score)):
            continue
        groups.setdefault((int(dim), int(n_states)), []).append(float(score))

    if not groups:
        _empty_axis(ax, "no GMRQ scores")
        return fig

    labels = [
        "dim {}\n{} states".format(dim, n_states)
        for (dim, n_states) in groups
    ]
    data = [np.asarray(values, dtype=float) for values in groups.values()]
    ax.boxplot(data, showfliers=False)
    ax.set_xticks(range(1, len(labels) + 1))
    ax.set_xticklabels(labels, fontsize="small")
    ax.set_ylabel("GMRQ score")
    ax.set_title("GMRQ cross-validation")
    fig.tight_layout()
    return fig


def figure_ck(msm_prob: Sequence[float], md_prob: Sequence[float]) -> Any:
    """Chapman-Kolmogorov parity plot with the identity reference line."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(4.5, 4.5))
    msm = np.asarray(msm_prob, dtype=float)
    md = np.asarray(md_prob, dtype=float)
    mask = np.isfinite(msm) & np.isfinite(md)
    msm, md = msm[mask], md[mask]
    if msm.size == 0:
        _empty_axis(ax, "no Chapman-Kolmogorov data")
        return fig

    ax.scatter(msm, md, s=12, alpha=0.6, edgecolors="none")
    low = float(min(msm.min(), md.min(), 0.0))
    high = float(max(msm.max(), md.max(), 1.0))
    ax.plot([low, high], [low, high], color="black", linewidth=1.0, linestyle="--")
    ax.set_xlabel("MSM probability")
    ax.set_ylabel("MD estimate")
    ax.set_title("Chapman-Kolmogorov test")
    fig.tight_layout()
    return fig


def figure_tica_projection(
    projection: np.ndarray, frames_per_traj: Sequence[int]
) -> Any:
    """Scatter of IC1 vs IC2, coloured by trajectory."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(5.5, 4.5))
    points = np.asarray(projection, dtype=float)
    if points.ndim != 2 or points.shape[0] == 0 or points.shape[1] < 2:
        _empty_axis(ax, "no tICA projection")
        return fig

    start = 0
    for index, count in enumerate(frames_per_traj):
        stop = start + int(count)
        segment = points[start:stop]
        start = stop
        if segment.size == 0:
            continue
        ax.scatter(
            segment[:, 0],
            segment[:, 1],
            s=10,
            alpha=0.6,
            edgecolors="none",
            label="traj {}".format(index + 1),
        )
    ax.set_xlabel("tICA-1")
    ax.set_ylabel("tICA-2")
    ax.set_title("tICA projection")
    ax.legend(fontsize="small")
    fig.tight_layout()
    return fig


def _frame_microstates(
    dtrajs: Sequence[np.ndarray],
    state_map: Optional[np.ndarray],
    n_memberships: int,
) -> np.ndarray:
    """Concatenate dtrajs and map cluster labels onto trimmed microstates.

    ``-1`` marks a frame whose cluster state was trimmed by ``build``; those
    frames carry no MSM weight and are dropped by the caller.
    """

    arrays = [np.asarray(dtraj, dtype=np.intp) for dtraj in dtrajs]
    labels = (
        np.concatenate(arrays) if arrays else np.zeros((0,), dtype=np.intp)
    )
    if labels.size == 0:
        return labels

    if state_map is None:
        mapped = labels.copy()
        mapped[(mapped < 0) | (mapped >= n_memberships)] = -1
        return mapped

    state_map = np.asarray(state_map, dtype=np.intp)
    if state_map.ndim != 1:
        raise PreflightError("msm state_map is not 1-D")
    size = max(int(labels.max()) + 1, int(state_map.max()) + 1)
    lookup = np.full(size, -1, dtype=np.intp)
    lookup[state_map] = np.arange(state_map.size, dtype=np.intp)
    mapped = np.full(labels.shape, -1, dtype=np.intp)
    valid = (labels >= 0) & (labels < size)
    mapped[valid] = lookup[labels[valid]]
    return mapped


def figure_fes(
    projection: np.ndarray,
    dtrajs: Sequence[np.ndarray],
    memberships: np.ndarray,
    stationary: np.ndarray,
    temperature_K: float,
    state_map: Optional[np.ndarray] = None,
    bins: int = 40,
) -> Any:
    """Unbiased free-energy landscape on tICA-1/2 with MSM weights."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(6.0, 4.8))

    points = np.asarray(projection, dtype=float)
    memberships = np.asarray(memberships, dtype=float)
    stationary = np.asarray(stationary, dtype=float)
    if points.ndim != 2 or points.shape[1] < 2 or points.shape[0] == 0:
        _empty_axis(ax, "no tICA projection for a free-energy landscape")
        return fig

    microstates = _frame_microstates(
        dtrajs, state_map, int(memberships.shape[0])
    )
    if microstates.shape[0] != points.shape[0]:
        raise PreflightError(
            "tICA projection rows ({}) do not match cluster frames ({})".format(
                points.shape[0], microstates.shape[0]
            )
        )
    if memberships.ndim != 2 or memberships.shape[1] != stationary.shape[0]:
        raise PreflightError(
            "macro memberships ({} columns) and stationary ({}) disagree".format(
                memberships.shape[1] if memberships.ndim == 2 else "?",
                stationary.shape[0],
            )
        )

    valid = microstates >= 0
    if not np.any(valid):
        _empty_axis(ax, "no frames map onto MSM microstates")
        return fig
    if int(microstates[valid].max()) >= int(memberships.shape[0]):
        raise PreflightError(
            "mapped microstate {} is outside the {} membership rows".format(
                int(microstates[valid].max()), memberships.shape[0]
            )
        )

    weights = memberships[microstates[valid]] @ stationary
    x = points[valid, 0]
    y = points[valid, 1]
    histogram, xedges, yedges = np.histogram2d(
        x, y, bins=int(bins), weights=weights
    )
    total = float(histogram.sum())
    if total <= 0.0:
        _empty_axis(ax, "free-energy weights are all zero")
        return fig

    probability = histogram / total
    with np.errstate(divide="ignore"):
        free_energy = -BOLTZMANN_KJ_PER_MOL_K * float(temperature_K) * np.log(
            probability
        )
    free_energy[~np.isfinite(free_energy)] = np.nan

    mesh = ax.pcolormesh(
        xedges,
        yedges,
        np.ma.masked_invalid(free_energy.T),
        shading="auto",
        cmap="viridis",
    )
    colorbar = fig.colorbar(mesh, ax=ax)
    colorbar.set_label("F (kJ/mol)")
    ax.set_xlabel("tICA-1")
    ax.set_ylabel("tICA-2")
    ax.set_title("Free-energy landscape (unbiased MSM weights)")
    fig.tight_layout()
    return fig


def figure_network(coarse_tpm: np.ndarray, stationary: np.ndarray) -> Any:
    """Macrostate network: nodes on a circle, arrows for likely transitions."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(5.0, 5.0))
    tpm = np.asarray(coarse_tpm, dtype=float)
    stationary = np.asarray(stationary, dtype=float)
    if tpm.ndim != 2 or tpm.shape[0] != tpm.shape[1] or tpm.shape[0] == 0:
        _empty_axis(ax, "no macrostate transition matrix")
        return fig

    n_states = int(tpm.shape[0])
    angles = np.linspace(0.0, 2.0 * np.pi, n_states, endpoint=False)
    positions = np.column_stack([np.cos(angles), np.sin(angles)])

    if stationary.shape[0] == n_states and stationary.max() > 0:
        sizes = 300.0 + 2200.0 * stationary / float(stationary.max())
    else:
        sizes = np.full(n_states, 500.0)
    ax.scatter(
        positions[:, 0],
        positions[:, 1],
        s=sizes,
        color="#4c72b0",
        edgecolors="black",
        zorder=3,
    )
    for index in range(n_states):
        ax.text(
            positions[index, 0] * 1.15,
            positions[index, 1] * 1.15,
            "M{}".format(index),
            ha="center",
            va="center",
            fontsize="small",
        )

    threshold = 1.0 / float(n_states)
    for origin in range(n_states):
        for target in range(n_states):
            if origin == target:
                continue
            weight = float(tpm[origin, target])
            if weight <= threshold:
                continue
            ax.annotate(
                "",
                xy=positions[target] * 0.82,
                xytext=positions[origin] * 0.82,
                arrowprops=dict(
                    arrowstyle="-|>",
                    color=plt.cm.viridis(min(weight, 1.0)),
                    linewidth=1.0 + 3.0 * weight,
                    alpha=0.8,
                    connectionstyle="arc3,rad=0.18",
                ),
            )

    ax.set_xlim(-1.4, 1.4)
    ax.set_ylim(-1.4, 1.4)
    ax.set_aspect("equal")
    ax.set_title("Macrostate network (arrows > {:.3g})".format(threshold))
    ax.set_axis_off()
    fig.tight_layout()
    return fig


def figure_populations(stationary: np.ndarray) -> Any:
    """Bar chart of the macrostate stationary distribution."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(5.5, 4.0))
    stationary = np.asarray(stationary, dtype=float)
    if stationary.size == 0:
        _empty_axis(ax, "no macrostate populations")
        return fig

    indices = np.arange(stationary.shape[0])
    ax.bar(indices, stationary, color="#4c72b0")
    ax.set_xticks(indices)
    ax.set_xticklabels(["M{}".format(index) for index in indices])
    ax.set_ylabel("stationary probability")
    ax.set_xlabel("macrostate")
    ax.set_title("Macrostate populations")
    fig.tight_layout()
    return fig


def figure_flux(
    origins: Sequence[int],
    targets: Sequence[int],
    fluxes: Sequence[float],
    max_rows: int = 20,
) -> Any:
    """Horizontal bars of the largest net reactive fluxes."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    origins = np.asarray(origins, dtype=int).reshape(-1)
    targets = np.asarray(targets, dtype=int).reshape(-1)
    fluxes = np.asarray(fluxes, dtype=float).reshape(-1)
    if fluxes.size == 0:
        _empty_axis(ax, "no reactive fluxes (TPT)")
        return fig

    order = np.argsort(fluxes)[::-1][: int(max_rows)]
    labels = [
        "M{} -> M{}".format(int(origins[index]), int(targets[index]))
        for index in order
    ]
    values = fluxes[order]
    ax.barh(range(len(values)), values, color="#dd8452")
    ax.set_yticks(range(len(values)))
    ax.set_yticklabels(labels, fontsize="small")
    ax.invert_yaxis()
    ax.set_xlabel("net flux")
    ax.set_title("Top reactive fluxes")
    fig.tight_layout()
    return fig


def figure_mfpt(mfpt: np.ndarray) -> Any:
    """Heatmap of the mean-first-passage-time matrix."""

    plt = _require_matplotlib()
    fig, ax = plt.subplots(figsize=(5.5, 4.8))
    matrix = np.asarray(mfpt, dtype=float)
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or matrix.size == 0:
        _empty_axis(ax, "no MFPT matrix")
        return fig

    image = ax.imshow(matrix, cmap="magma")
    colorbar = fig.colorbar(image, ax=ax)
    colorbar.set_label("MFPT (lag steps)")
    n_states = int(matrix.shape[0])
    ax.set_xticks(range(n_states))
    ax.set_yticks(range(n_states))
    ax.set_xticklabels(["M{}".format(index) for index in range(n_states)])
    ax.set_yticklabels(["M{}".format(index) for index in range(n_states)])
    ax.set_xlabel("target")
    ax.set_ylabel("origin")
    ax.set_title("Mean first-passage times")
    if n_states <= 8:
        for row in range(n_states):
            for column in range(n_states):
                ax.text(
                    column,
                    row,
                    "{:.2g}".format(matrix[row, column]),
                    ha="center",
                    va="center",
                    color="white" if matrix[row, column] < matrix.max() / 2 else "black",
                    fontsize="x-small",
                )
    fig.tight_layout()
    return fig

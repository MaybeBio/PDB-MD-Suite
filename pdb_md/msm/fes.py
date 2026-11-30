"""Enhanced-sampling post-analysis: metadynamics, reweighting and WHAM.

The helpers here deliberately depend only on numpy (a core, transitive
dependency via Biopython).  No pandas, deeptime or mdtraj import is needed, so
``pdb-md fes`` works on a bare install.

Conventions
-----------
* PLUMED HILLS columns are ``time, cv1[, cv2], sigma1[, sigma2], height[, biasf]``.
* COLVAR files carry a ``#! FIELDS ...`` header naming their columns.
* The bias potential ``V`` is returned on a grid of shape ``(ny, nx)``; the
  1D case keeps a length-1 ``y`` axis so the array layout is uniform.
* ``k_B = 0.00831446261815324`` kJ/mol/K, matching the MSM report stage.
"""

from io import StringIO
from pathlib import Path
import shutil
import subprocess
from typing import Optional, Sequence, Tuple

import numpy as np

from .errors import MsmError

#: Boltzmann constant in kJ/mol/K.
BOLTZMANN_KJ_PER_MOL_K = 0.00831446261815324

#: Number of points per grid axis produced by :func:`sum_hills`.
GRID_POINTS = 200

#: Gaussian tails are sampled out to this many standard deviations.
GRID_SIGMA_PADDING = 4.0

#: Install hint for the external GROMACS binary used by :func:`run_wham`.
_GMX_HINT = "Install GROMACS and make sure 'gmx' is on PATH."


def _read_plumed(path: Path) -> Tuple[np.ndarray, Optional[list]]:
    """Read a PLUMED data file, skipping ``#!`` / ``#`` header and comment lines.

    Returns ``(data, names)`` where ``names`` comes from a ``#! FIELDS`` header
    (or ``None`` when there is no such header).
    """

    names = None
    rows = []
    with open(path, "r") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#!"):
                tokens = stripped[2:].split()
                if tokens and tokens[0] == "FIELDS":
                    names = tokens[1:]
                continue
            if stripped.startswith("#"):
                continue
            rows.append(stripped)

    if not rows:
        raise ValueError("no data rows found in {}".format(path))

    data = np.loadtxt(StringIO("\n".join(rows)))
    return np.atleast_2d(data), names


def _as_array(table) -> np.ndarray:
    """Return ``table`` as a 2D numpy array, reading a path when necessary."""

    if isinstance(table, (str, Path)):
        data, _ = _read_plumed(Path(table))
        return data
    array = np.asarray(table, dtype=float)
    if array.ndim == 1:
        array = array[np.newaxis, :]
    return array


def _hills_columns(data: np.ndarray):
    """Split a HILLS table into ``(cv1, cv2, sigma1, sigma2, height)`` columns.

    ``cv2`` / ``sigma2`` are ``None`` for a 1D HILLS file.
    """

    ncols = data.shape[1]
    if ncols in (4, 5):
        return data[:, 1], None, data[:, 2], None, data[:, 3]
    if ncols in (6, 7):
        return data[:, 1], data[:, 2], data[:, 3], data[:, 4], data[:, 5]
    raise ValueError(
        "unsupported HILLS column count {}; expected 4-7 columns "
        "(time, cv1[, cv2], sigma1[, sigma2], height[, biasf])".format(ncols)
    )


def sum_hills(hills, temp: float, bias_factor: Optional[float] = None):
    """Sum Gaussian hills onto a regular grid and return the bias potential.

    Parameters
    ----------
    hills:
        A PLUMED HILLS path or a 2D array with columns
        ``time, cv1[, cv2], sigma1[, sigma2], height[, biasf]``.
    temp:
        Temperature in K.  Accepted for API symmetry with the other helpers
        and for :func:`fes_from_bias`; the bias sum itself is
        temperature-independent.
    bias_factor:
        Well-tempered bias factor ``gamma``.  Accepted for API compatibility;
        the *bias potential* does not depend on it, only the free-energy
        estimate in :func:`fes_from_bias` does.

    Returns
    -------
    ``(V, x, y)`` where ``V`` has shape ``(ny, nx)``.  Each axis spans
    ``[min - 4*max_sigma, max + 4*max_sigma]`` with :data:`GRID_POINTS` points.
    For 1D HILLS, ``y = np.array([0.0])``.
    """

    data = _as_array(hills)
    cv1, cv2, sigma1, sigma2, height = _hills_columns(data)

    sigma1 = np.asarray(sigma1, dtype=float)
    height = np.asarray(height, dtype=float)

    pad = GRID_SIGMA_PADDING * float(np.max(sigma1))
    x = np.linspace(float(np.min(cv1)) - pad, float(np.max(cv1)) + pad, GRID_POINTS)

    if cv2 is None or sigma2 is None:
        y = np.array([0.0])
        V = np.zeros((1, x.size), dtype=float)
        for center, width, h in zip(cv1, sigma1, height):
            V[0] += h * np.exp(-((x - center) ** 2) / (2.0 * width * width))
        return V, x, y

    sigma2 = np.asarray(sigma2, dtype=float)
    pad_y = GRID_SIGMA_PADDING * float(np.max(sigma2))
    y = np.linspace(float(np.min(cv2)) - pad_y, float(np.max(cv2)) + pad_y, GRID_POINTS)

    xx, yy = np.meshgrid(x, y)
    V = np.zeros_like(xx, dtype=float)
    for c1, c2, w1, w2, h in zip(cv1, cv2, sigma1, sigma2, height):
        V += h * np.exp(
            -((xx - c1) ** 2) / (2.0 * w1 * w1)
            - ((yy - c2) ** 2) / (2.0 * w2 * w2)
        )
    return V, x, y


def fes_from_bias(
    V: np.ndarray, temp: float, bias_factor: Optional[float] = None
) -> np.ndarray:
    """Estimate a free-energy surface from a bias potential.

    ``bias_factor is None`` is plain metadynamics: at convergence the bias
    approximately cancels the underlying free energy, so ``F = -V``.

    ``bias_factor = gamma > 1`` is well-tempered metadynamics.  At convergence
    the deposited bias is ``V(s) = -((gamma - 1) / gamma) F(s)``, so the
    unbiased estimate is ``F = -V * gamma / (gamma - 1)``.  This is an
    *estimate* that assumes the bias has converged; it is not a substitute for
    proper reweighting.

    ``bias_factor <= 1`` is rejected: ``gamma = 1`` means no bias temperature
    (``Delta T = 0``), for which the transform is undefined.  Use
    ``bias_factor=None`` for plain metadynamics.
    """

    V = np.asarray(V, dtype=float)
    if bias_factor is None:
        return -V

    gamma = float(bias_factor)
    if gamma <= 1.0:
        raise MsmError(
            "bias_factor must be > 1 for well-tempered metadynamics "
            "(got {})".format(gamma),
            hint="gamma = 1 means no bias temperature; use bias_factor=None "
            "for plain metadynamics.",
        )
    return -V * gamma / (gamma - 1.0)


def _resolve_column(spec, names: Optional[Sequence[str]], ncols: int) -> int:
    """Resolve a column given by name or integer index."""

    if isinstance(spec, (int, np.integer)):
        index = int(spec)
        if index < 0 or index >= ncols:
            raise ValueError(
                "column index {} out of range for {} columns".format(index, ncols)
            )
        return index
    if names is not None and spec in names:
        return list(names).index(spec)
    raise ValueError(
        "unknown column {!r}; available columns: {}".format(
            spec, ", ".join(names) if names else "<no FIELDS header>"
        )
    )


def _default_cv_columns(names, ncols: int, bias_index: int) -> list:
    """First two non-time, non-bias columns (or one when only one remains).

    The bias column is always excluded: a minimal ``time, cv1, bias`` COLVAR
    must yield a 1D free-energy surface over ``cv1`` rather than a 2D surface
    over ``(cv1, bias)``.
    """

    if names is not None:
        candidates = [i for i, name in enumerate(names) if name != "time"]
    else:
        candidates = list(range(1, ncols))
    candidates = [index for index in candidates if index != bias_index]
    if not candidates:
        raise MsmError(
            "no collective-variable column remains after excluding the bias "
            "column",
            hint="Pass cv_cols/cv_col explicitly to choose the CV column(s).",
        )
    return candidates[:2]


def reweight_fes(
    colvar,
    bias_col,
    temp: float,
    bins: int = 100,
    ranges=None,
    cv_cols=None,
) -> dict:
    """Reweight a COLVAR trajectory by its bias to estimate a free-energy surface.

    Weights are ``w = exp((bias - max(bias)) / (k_B T))``, normalized to sum to
    one.  The weighted histogram is inverted with ``F = -k_B T ln(hist)``;
    empty bins are returned as ``+inf``.  ``ess`` is the effective sample size
    ``(sum w)^2 / sum(w^2)``.

    Parameters
    ----------
    colvar:
        PLUMED COLVAR path (with a ``#! FIELDS`` header) or a 2D array.
    bias_col:
        Bias column name (for a COLVAR file) or integer index.
    cv_cols:
        Collective-variable columns, by name or index.  Defaults to the first
        two non-time columns (one when only one exists).
    ranges:
        Optional ``[(min, max), ...]`` bounds, one per CV, passed to the
        histogram builder.  ``None`` uses the data range.

    Returns
    -------
    dict with ``fes``, ``histogram`` (both ``(ny, nx)``), ``x``, ``y``,
    ``ess`` and ``n_frames``.  For a 1D CV, ``y = np.array([0.0])``.
    """

    if isinstance(colvar, (str, Path)):
        data, names = _read_plumed(Path(colvar))
    else:
        data = np.asarray(colvar, dtype=float)
        if data.ndim == 1:
            data = data[np.newaxis, :]
        names = None

    ncols = data.shape[1]
    n_frames = data.shape[0]
    kt = BOLTZMANN_KJ_PER_MOL_K * float(temp)

    bias_index = _resolve_column(bias_col, names, ncols)
    if cv_cols is None:
        cv_indices = _default_cv_columns(names, ncols, bias_index)
    elif isinstance(cv_cols, (int, np.integer, str)):
        cv_indices = [_resolve_column(cv_cols, names, ncols)]
    else:
        cv_indices = [_resolve_column(col, names, ncols) for col in cv_cols]

    bias = data[:, bias_index].astype(float)
    weights = np.exp((bias - np.max(bias)) / kt)
    weights = weights / np.sum(weights)

    cv_values = data[:, cv_indices].astype(float)

    if ranges is not None:
        ranges = list(ranges)
        # Accept a bare ``(lo, hi)`` pair for a single CV.
        if len(cv_indices) == 1 and len(ranges) == 2 and np.isscalar(ranges[0]):
            ranges = [tuple(ranges)]
        else:
            ranges = [tuple(pair) for pair in ranges]
        if len(ranges) != len(cv_indices):
            raise MsmError(
                "ranges has {} entries but {} CV column(s) were selected".format(
                    len(ranges), len(cv_indices)
                ),
                hint="Pass exactly one (min, max) range per CV axis.",
            )

    if len(cv_indices) == 1:
        histogram, edges = np.histogram(
            cv_values[:, 0],
            bins=bins,
            weights=weights,
            range=ranges[0] if ranges else None,
        )
        x = 0.5 * (edges[:-1] + edges[1:])
        y = np.array([0.0])
        histogram = histogram[np.newaxis, :]
    else:
        histogram_xy, edges_x, edges_y = np.histogram2d(
            cv_values[:, 0],
            cv_values[:, 1],
            bins=bins,
            weights=weights,
            range=(ranges[0], ranges[1]) if ranges else None,
        )
        x = 0.5 * (edges_x[:-1] + edges_x[1:])
        y = 0.5 * (edges_y[:-1] + edges_y[1:])
        histogram = histogram_xy.T

    fes = np.full(histogram.shape, np.inf, dtype=float)
    occupied = histogram > 0.0
    fes[occupied] = -kt * np.log(histogram[occupied])

    ess = float(np.sum(weights) ** 2 / np.sum(weights ** 2))

    return {
        "fes": fes,
        "histogram": histogram,
        "x": x,
        "y": y,
        "ess": ess,
        "n_frames": n_frames,
    }


def run_wham(windows: Path, gmx: str = "gmx", out: Optional[Path] = None) -> None:
    """Run ``gmx wham`` on an umbrella-sampling window directory.

    ``windows`` must contain ``tpr-files.dat`` and ``pullf-files.dat``.  The
    ``gmx`` executable is resolved from ``PATH`` (or accepted as an existing
    path).  Results are written to ``out/pmf.xvg`` and ``out/histo.xvg``.
    A missing prerequisite or a non-zero exit raises :class:`MsmError`.
    """

    # Resolve both paths before building the command: ``cwd`` is set to the
    # windows directory, so a relative path would otherwise be resolved twice
    # (once here, once against ``cwd``) and point at the wrong place.
    windows = Path(windows).resolve()
    if out is None:
        out = windows
    out = Path(out).resolve()

    for required in ("tpr-files.dat", "pullf-files.dat"):
        candidate = windows / required
        if not candidate.exists():
            raise MsmError(
                "missing {} in {}".format(required, windows),
                hint="gmx wham needs tpr-files.dat and pullf-files.dat.",
            )

    executable = shutil.which(gmx)
    if executable is None and Path(gmx).exists():
        executable = str(Path(gmx))
    if executable is None:
        raise MsmError(
            "could not find the gmx executable {!r}".format(gmx),
            hint=_GMX_HINT,
        )

    out.mkdir(parents=True, exist_ok=True)
    command = [
        executable,
        "wham",
        "-it",
        str(windows / "tpr-files.dat"),
        "-if",
        str(windows / "pullf-files.dat"),
        "-o",
        str(out / "pmf.xvg"),
        "-hist",
        str(out / "histo.xvg"),
    ]

    # Run inside ``windows`` so relative paths inside the .dat lists resolve.
    completed = subprocess.run(
        command, capture_output=True, text=True, cwd=str(windows)
    )
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-20:]
        raise MsmError(
            "gmx wham failed with exit code {}".format(completed.returncode),
            hint="\n".join(tail) or "no diagnostic output",
        )

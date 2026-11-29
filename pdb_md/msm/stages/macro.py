"""``macro`` stage: PCCA+ coarse-graining of the microstate MSM.

The stage reads ``msm/tpm.npy`` and ``msm/eigenvalues.npy`` from the ``build``
stage and produces a small macrostate model below ``<root>/macro``:

* ``macro/memberships.npy`` -- PCCA+ soft memberships, shape
  ``(n_microstates, n_macrostates)``; each row sums to one.
* ``macro/coarse_tpm.npy`` -- ``M.T @ tpm @ M``, row-normalized to a
  row-stochastic macrostate transition matrix.
* ``macro/stationary.npy`` -- the coarse stationary distribution
  ``pi @ M``, where ``pi`` is the microstate stationary distribution.
* ``macro/meta.json`` -- the chosen ``n_macrostates`` and how it was chosen.

Choosing ``n_macrostates``
--------------------------
When ``macro.n_macrostates`` is an integer it is used verbatim (and validated
against the state count by the backend).  When it is ``null`` -- only allowed
when ``tpt`` is disabled, which the config validator enforces -- the count is
estimated from the eigenvalue spectrum: after dropping the stationary
eigenvalue at index 0, the ratio of each consecutive pair of the next up to
nine eigenvalues is taken and ``n = argmax(ratio) + 2``, i.e. the larger
member of the widest gap.  The estimate is clamped to
``[2, min(10, n_states)]``.

A fully degenerate coarse transition row would make normalization undefined;
rather than silently uniformizing it the stage raises
:class:`~pdb_md.msm.errors.BackendError` naming the offending row.
"""

import json
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

import numpy as np

from ..config import MsmRunConfig
from ..errors import BackendError, PreflightError
from ..state import file_fingerprint, hash_or_missing, sha256_parts

#: Artifact file names (relative to ``<root>/macro``).
_ARTIFACTS = ("memberships.npy", "coarse_tpm.npy", "stationary.npy", "meta.json")

#: Rows whose sum is at or below this magnitude cannot be normalized.
_ROW_SUM_TOL = 1e-12

#: Upper bound on the auto-estimated macrostate count.
_MAX_AUTO_MACROSTATES = 10


def _estimate_n_macrostates(eigenvalues: np.ndarray, n_states: int) -> int:
    """Estimate the macrostate count from the largest eigenvalue gap.

    ``eigenvalues`` is sorted descending and its leading (stationary)
    eigenvalue is dropped.  The ratio ``eig[i] / eig[i+1]`` is formed for the
    next up to nine eigenvalues; the index of the largest ratio ``j`` gives
    ``n = j + 2`` (the larger member of that gap).  The result is clamped to
    ``[2, min(10, n_states)]``.
    """

    if int(n_states) < 2:
        raise PreflightError(
            "PCCA+ needs at least two microstates (got {})".format(n_states)
        )

    values = np.sort(np.asarray(eigenvalues, dtype=float))[::-1]
    tail = values[1:]  # drop the stationary eigenvalue at index 0

    if tail.size >= 2:
        pairs = min(_MAX_AUTO_MACROSTATES - 1, tail.size - 1)
        with np.errstate(divide="ignore", invalid="ignore"):
            ratios = tail[:pairs] / tail[1 : pairs + 1]
        # 0/0 is not a usable gap; an infinite ratio (zero denominator) is the
        # widest possible gap and is kept.
        ratios = np.where(np.isnan(ratios), -np.inf, ratios)
        estimate = int(np.argmax(ratios)) + 2
    else:
        estimate = 2

    upper = min(_MAX_AUTO_MACROSTATES, int(n_states))
    return max(2, min(estimate, upper))


class MacroStage:
    """Coarse-grain the microstate MSM with PCCA+."""

    key = "macro"
    deps = ("build",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        macro_root = Path(root) / "macro"
        return [macro_root / name for name in _ARTIFACTS]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        msm_root = Path(root) / "msm"
        parts = [sha256_parts([asdict(cfg.macro)])]
        for name in ("tpm.npy", "eigenvalues.npy", "meta.json"):
            parts.append(
                hash_or_missing(msm_root / name, root, hash_fn=file_fingerprint)
            )
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)
        backend = ctx.backend

        msm_root = root / "msm"
        tpm = np.asarray(np.load(msm_root / "tpm.npy"), dtype=float)
        eigenvalues = np.asarray(np.load(msm_root / "eigenvalues.npy"), dtype=float)
        n_states = int(tpm.shape[0])

        requested = cfg.macro.n_macrostates
        if requested is None:
            n_macrostates = _estimate_n_macrostates(eigenvalues, n_states)
            auto_estimated = True
        else:
            n_macrostates = int(requested)
            auto_estimated = False

        memberships = np.asarray(
            backend.pcca(tpm, n_macrostates), dtype=float
        )
        pi = np.asarray(
            backend.stationary_distribution(tpm), dtype=float
        )
        pi_coarse = pi @ memberships

        coarse_tpm = memberships.T @ tpm @ memberships
        row_sums = coarse_tpm.sum(axis=1)
        degenerate = np.flatnonzero(np.abs(row_sums) <= _ROW_SUM_TOL)
        if degenerate.size:
            row = int(degenerate[0])
            raise BackendError(
                "coarse_tpm row {} sums to {:.3e}; cannot row-normalize "
                "(PCCA+ produced an empty macrostate)".format(
                    row, float(row_sums[row])
                )
            )
        coarse_tpm = coarse_tpm / row_sums[:, None]

        macro_root = root / "macro"
        macro_root.mkdir(parents=True, exist_ok=True)
        np.save(macro_root / "memberships.npy", memberships)
        np.save(macro_root / "coarse_tpm.npy", coarse_tpm)
        np.save(macro_root / "stationary.npy", pi_coarse)

        meta = {
            "n_states": n_states,
            "n_macrostates": int(n_macrostates),
            "requested_n_macrostates": (
                None if requested is None else int(requested)
            ),
            "auto_estimated": bool(auto_estimated),
            "method": cfg.macro.method,
            "backend": getattr(backend, "name", None),
            "backend_version": getattr(backend, "version", None),
        }
        (macro_root / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        macro_root = Path(root) / "macro"
        for name in _ARTIFACTS:
            if not (macro_root / name).is_file():
                raise PreflightError(
                    "macro artifact missing: {}".format(macro_root / name)
                )

        memberships = np.load(macro_root / "memberships.npy")
        coarse_tpm = np.load(macro_root / "coarse_tpm.npy")
        stationary = np.load(macro_root / "stationary.npy")

        if memberships.ndim != 2:
            raise PreflightError(
                "macro memberships is not 2-D (shape {})".format(
                    memberships.shape
                )
            )
        n_states, n_macrostates = memberships.shape
        if not np.allclose(memberships.sum(axis=1), 1.0, atol=1e-6):
            raise PreflightError("macro memberships rows do not sum to 1")

        if coarse_tpm.shape != (n_macrostates, n_macrostates):
            raise PreflightError(
                "macro coarse_tpm has shape {} but expected ({}, {})".format(
                    coarse_tpm.shape, n_macrostates, n_macrostates
                )
            )
        if not np.allclose(coarse_tpm.sum(axis=1), 1.0, atol=1e-6):
            raise PreflightError("macro coarse_tpm rows do not sum to 1")

        if stationary.shape != (n_macrostates,):
            raise PreflightError(
                "macro stationary has shape {} but expected ({},)".format(
                    stationary.shape, n_macrostates
                )
            )
        if not np.isclose(stationary.sum(), 1.0, atol=1e-6):
            raise PreflightError("macro stationary does not sum to 1")

        try:
            meta = json.loads((macro_root / "meta.json").read_text())
        except (OSError, ValueError) as exc:
            raise PreflightError(
                "macro meta.json is not valid JSON: {}".format(exc)
            ) from exc
        if int(meta.get("n_states", -1)) != int(n_states):
            raise PreflightError(
                "macro meta.json n_states does not match memberships"
            )
        if int(meta.get("n_macrostates", -1)) != int(n_macrostates):
            raise PreflightError(
                "macro meta.json n_macrostates does not match memberships"
            )

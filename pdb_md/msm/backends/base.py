"""Backend-neutral protocol and result types for the MSM algorithm layer.

The MSM pipeline is written against this small protocol so the same stages can
run on deeptime, PyEMMA, MSMBuilder, or the subprocess adapter.  This module
imports only numpy and the standard library; the concrete backends are
responsible for importing their own engine lazily.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Tuple

import numpy as np


@dataclass(frozen=True)
class TransitionModel:
    """A fitted microstate MSM.

    ``counts`` is the (dense) transition count matrix, ``tpm`` the row-stochastic
    transition probability matrix, ``eigenvalues`` the model eigenvalues
    (descending, the first is the stationary eigenvalue ``1``), and
    ``lag_frames`` the lag time in frames at which it was estimated.
    """

    counts: np.ndarray
    tpm: np.ndarray
    eigenvalues: np.ndarray
    lag_frames: int


class Backend(Protocol):
    """Protocol implemented by every MSM engine adapter.

    ``features`` and ``dtrajs`` are always lists of 1-D arrays (one per
    trajectory), which keeps ragged trajectories representable.  ``tica``
    returns one concatenated 2-D projection; callers that need per-trajectory
    projections must split the rows themselves using the trailing dimension and
    the known per-trajectory frame counts.
    """

    name: str
    version: Optional[str]
    #: ``"in-process"`` for engines imported into this interpreter and
    #: ``"subprocess"`` for the worker-backed adapter.
    mode: str

    def tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> np.ndarray:
        """Fit tICA and return the concatenated ``(n_frames, dim)`` projection."""
        ...

    def tica_diagnostics(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Dict[str, Any]:
        """Optional diagnostics from the same tICA fit (e.g. singular values).

        Backends are not required to implement this.  Stage code probes for it
        with ``getattr`` and records an empty array when it is absent.
        """
        ...

    def cluster(
        self,
        projection: np.ndarray,
        method: str,
        n_microstates: int,
        seed: int,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Cluster a 2-D projection, returning ``(labels, centers)``."""
        ...

    def msm(
        self, dtrajs: List[np.ndarray], lag_frames: int, reversible: bool
    ) -> TransitionModel:
        """Estimate a microstate MSM from discrete trajectories."""
        ...

    def its(
        self, dtrajs: List[np.ndarray], lag_frames_list: List[int], n_eigs: int
    ) -> np.ndarray:
        """Return implied timescales, shape ``(len(lags), n_eigs)``, in frames."""
        ...

    def ck(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        ck_lags: List[int],
        n_states: int,
    ) -> Dict[str, Any]:
        """Run a Chapman-Kolmogorov test and return its curves."""
        ...

    def pcca(self, tpm: np.ndarray, n_macrostates: int) -> np.ndarray:
        """Return PCCA+ memberships of shape ``(n_states, n_macrostates)``."""
        ...

    def stationary_distribution(self, tpm: np.ndarray) -> np.ndarray:
        """Return the stationary distribution of ``tpm`` (a real vector)."""
        ...

    def tpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> Dict[str, Any]:
        """Return reactive fluxes and pathways between ``source`` and ``sink``."""
        ...

    def mfpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> np.ndarray:
        """Return the full mean-first-passage-time matrix."""
        ...

    def gmrq(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        folds: int,
        score_dim: int,
        seed: int,
        train_fraction: float = 0.5,
    ) -> Dict[str, Any]:
        """Return a held-out eigenvalue score summary (GMRQ approximation)."""
        ...

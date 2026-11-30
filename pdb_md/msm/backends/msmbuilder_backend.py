"""MSMBuilder implementation of the :class:`~pdb_md.msm.backends.base.Backend`.

MSMBuilder is an optional dependency and is imported lazily inside each
method.  A missing installation raises
:class:`~pdb_md.msm.errors.BackendError` with an install hint.

Differences from the deeptime/PyEMMA backends
---------------------------------------------
* MSMBuilder has no Chapman-Kolmogorov test, so :meth:`ck` raises a clear
  :class:`BackendError`.
* Its transition-matrix estimators are not used for PCCA+ directly: the
  supplied matrix is wrapped in a :class:`~msmbuilder.msm.MarkovStateModel`
  and lumped with :class:`~msmbuilder.lumping.PCCAPlus`; the returned
  memberships are one-hot rows built from ``microstate_mapping_`` (the
  protocol requires dense memberships).
* ITS rows keep the deeptime convention (column 0 is the stationary,
  infinite timescale); MSMBuilder's ``timescales_`` excludes it, so it is
  prepended.
* GMRQ is MSMBuilder's own estimator: per fold the model is fitted on the
  training trajectories and ``model.score(test)`` returns the generalized
  matrix Rayleigh quotient on the held-out trajectories.
* ``stationary_distribution`` is computed directly from the matrix (the
  estimator only exposes populations from a fitted sequence set).
"""

import importlib.metadata
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..errors import BackendError
from .base import TransitionModel
from .deeptime_backend import _dense, _validated_dtrajs, _validated_square
from .pyemma_backend import _gmrq_summary, expected_n_states, gmrq_splits

#: Install hint shown whenever MSMBuilder is missing.
_INSTALL_HINT = "pip install msmbuilder"


def _require_msmbuilder() -> Any:
    """Import and return the ``msmbuilder`` package or raise ``BackendError``."""

    try:
        import msmbuilder
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise BackendError(
            "msmbuilder is required for the msmbuilder MSM backend but is not "
            "installed",
            hint=_INSTALL_HINT,
        ) from exc
    return msmbuilder


def _version() -> Optional[str]:
    try:
        return importlib.metadata.version("msmbuilder")
    except Exception:  # pragma: no cover - metadata is normally present
        return None


def _stationary_distribution(matrix: np.ndarray) -> np.ndarray:
    """Return the stationary distribution of a row-stochastic matrix."""

    import scipy.linalg

    eigenvalues, eigenvectors = scipy.linalg.eig(np.asarray(matrix, dtype=float).T)
    index = int(np.argmin(np.abs(eigenvalues - 1.0)))
    vector = np.real(eigenvectors[:, index])
    vector = np.abs(vector)
    total = vector.sum()
    if not np.isfinite(total) or total <= 0.0:
        raise BackendError(
            "could not compute a stationary distribution from the transition matrix"
        )
    return vector / total


def _model_from_tpm(matrix: np.ndarray) -> Any:
    """Wrap a transition matrix in an unfitted :class:`MarkovStateModel`."""

    from msmbuilder.msm import MarkovStateModel

    n_states = int(matrix.shape[0])
    model = MarkovStateModel()
    model.transmat_ = np.asarray(matrix, dtype=float)
    model.n_states_ = n_states
    model.mapping_ = {index: index for index in range(n_states)}
    model.countsmat_ = np.asarray(matrix, dtype=float).copy()
    model.populations_ = _stationary_distribution(matrix)
    model._is_dirty = True
    return model


class MSMBuilderBackend:
    """MSM algorithms backed by MSMBuilder."""

    name = "msmbuilder"
    mode = "in-process"

    def __init__(self) -> None:
        self.version = _version()

    # -- dimensionality reduction -----------------------------------------

    def _fit_tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Tuple[Any, List[np.ndarray]]:
        _require_msmbuilder()
        from msmbuilder.decomposition import tICA

        if not isinstance(features, (list, tuple)) or len(features) == 0:
            raise BackendError("features must be a non-empty list of 2-D arrays")
        arrays = [np.asarray(feature, dtype=float) for feature in features]
        n_features = arrays[0].shape[1] if arrays[0].ndim == 2 else -1
        for index, array in enumerate(arrays):
            if array.ndim != 2:
                raise BackendError(
                    "features[{}] must be 2-D (got {} dimensions)".format(
                        index, array.ndim
                    )
                )
            if array.shape[1] != n_features:
                raise BackendError(
                    "features[{}] has {} columns but features[0] has {}".format(
                        index, array.shape[1], n_features
                    )
                )
        lag_frames = int(lag_frames)
        dim = int(dim)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))
        if dim < 1:
            raise BackendError("dim must be >= 1 (got {})".format(dim))

        try:
            model = tICA(lag_time=lag_frames, n_components=dim).fit(arrays)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder tICA failed: {}".format(exc)) from exc
        return model, arrays

    def tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> np.ndarray:
        model, arrays = self._fit_tica(features, lag_frames, dim)
        try:
            projected = model.transform(arrays)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder tICA failed: {}".format(exc)) from exc
        return np.concatenate([np.asarray(output) for output in projected], axis=0)

    def tica_diagnostics(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Dict[str, Any]:
        model, _ = self._fit_tica(features, lag_frames, dim)
        return {"singular_values": np.asarray(model.eigenvalues_, dtype=float)}

    # -- clustering --------------------------------------------------------

    def cluster(
        self,
        projection: np.ndarray,
        method: str,
        n_microstates: int,
        seed: int,
    ) -> Tuple[np.ndarray, np.ndarray]:
        points = np.asarray(projection, dtype=float)
        if points.ndim != 2:
            raise BackendError(
                "projection must be 2-D (got {} dimension(s))".format(points.ndim)
            )
        n_microstates = int(n_microstates)
        if n_microstates < 1:
            raise BackendError(
                "n_microstates must be >= 1 (got {})".format(n_microstates)
            )
        method = str(method)

        if method == "kcenters":
            _require_msmbuilder()
            from msmbuilder.cluster import KCenters

            try:
                estimator = KCenters(
                    n_clusters=n_microstates,
                    metric="euclidean",
                    random_state=int(seed),
                ).fit([points])
                labels = np.concatenate(
                    [np.asarray(label, dtype=np.intp) for label in estimator.labels_]
                )
                centers = np.asarray(estimator.cluster_centers_, dtype=float)
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError(
                    "msmbuilder KCenters failed: {}".format(exc)
                ) from exc
            return labels, centers

        if method == "kmeans":
            _require_msmbuilder()
            from msmbuilder.cluster import KMeans

            try:
                estimator = KMeans(
                    n_clusters=n_microstates, random_state=int(seed)
                ).fit([points])
                labels = np.concatenate(
                    [np.asarray(labels, dtype=np.intp) for labels in estimator.labels_]
                )
                centers = np.asarray(estimator.cluster_centers_, dtype=float)
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError("msmbuilder KMeans failed: {}".format(exc)) from exc
            return labels, centers

        raise BackendError(
            "unknown clustering method {!r} (expected 'kcenters' or 'kmeans')".format(
                method
            )
        )

    # -- MSM ---------------------------------------------------------------

    def msm(
        self, dtrajs: List[np.ndarray], lag_frames: int, reversible: bool
    ) -> TransitionModel:
        _require_msmbuilder()
        from msmbuilder.msm import MarkovStateModel

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))

        try:
            # ``ergodic_cutoff=0`` keeps every labelled microstate; the
            # pseudocount makes the MLE estimator well-defined without the
            # "mle + ergodic_cutoff<=0" warning.
            model = MarkovStateModel(
                lag_time=lag_frames,
                reversible_type="mle" if reversible else None,
                ergodic_cutoff=0,
                prior_counts=1,
            ).fit(trajectories)
            counts = _dense(model.countsmat_)
            tpm = np.asarray(model.transmat_, dtype=float)
            eigenvalues = np.real(np.asarray(model.eigenvalues_)).astype(float)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder MSM estimation failed: {}".format(exc)) from exc

        n_expected = expected_n_states(trajectories)
        if tpm.shape[0] != n_expected:
            raise BackendError(
                "msmbuilder returned an MSM with {} states but the "
                "discretization has {} states; engine-side trimming removed "
                "microstates. Re-cluster with a larger n_microstates or use a "
                "longer lag.".format(tpm.shape[0], n_expected)
            )

        return TransitionModel(
            counts=counts,
            tpm=tpm,
            eigenvalues=eigenvalues,
            lag_frames=lag_frames,
        )

    # -- implied timescales ------------------------------------------------

    def its(
        self, dtrajs: List[np.ndarray], lag_frames_list: List[int], n_eigs: int
    ) -> np.ndarray:
        _require_msmbuilder()
        from msmbuilder.msm import MarkovStateModel

        trajectories = _validated_dtrajs(dtrajs)
        if not isinstance(lag_frames_list, (list, tuple)) or not lag_frames_list:
            raise BackendError("lag_frames_list must be a non-empty list of integers")
        lags = [int(lag) for lag in lag_frames_list]
        n_eigs = int(n_eigs)
        if n_eigs < 1:
            raise BackendError("n_eigs must be >= 1 (got {})".format(n_eigs))

        result = np.full((len(lags), n_eigs), np.nan, dtype=float)
        for row, lag in enumerate(lags):
            if lag < 1:
                continue
            try:
                model = MarkovStateModel(
                    lag_time=lag, reversible_type="mle"
                ).fit(trajectories)
                values = (
                    np.real(np.asarray(model.timescales_)).astype(float)
                    if n_eigs > 1
                    else np.empty(0)
                )
            except Exception:
                continue
            result[row, 0] = np.inf  # stationary timescale, dropped by stages
            width = min(values.size, n_eigs - 1)
            result[row, 1 : 1 + width] = values[:width]
        return result

    # -- Chapman-Kolmogorov ------------------------------------------------

    def ck(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        ck_lags: List[int],
        n_states: int,
    ) -> Dict[str, Any]:
        _ = (dtrajs, lag_frames, ck_lags, n_states)
        raise BackendError(
            "CK test is not available in the msmbuilder backend; use deeptime or "
            "pyemma"
        )

    # -- PCCA+ -------------------------------------------------------------

    def pcca(self, tpm: np.ndarray, n_macrostates: int) -> np.ndarray:
        _require_msmbuilder()
        from msmbuilder.lumping import PCCAPlus

        matrix = _validated_square(tpm, "tpm")
        n_states = int(matrix.shape[0])
        n_macrostates = int(n_macrostates)
        if n_macrostates < 1 or n_macrostates > n_states:
            raise BackendError(
                "n_macrostates must satisfy 1 <= n_macrostates <= n_states "
                "(got {} for {} states)".format(n_macrostates, n_states)
            )
        try:
            base = _model_from_tpm(matrix)
            lumper = PCCAPlus(n_macrostates=n_macrostates, do_minimization=False)
            for attribute in (
                "transmat_",
                "populations_",
                "mapping_",
                "countsmat_",
                "n_states_",
            ):
                setattr(lumper, attribute, getattr(base, attribute))
            lumper._is_dirty = True
            lumper._do_lumping()
            mapping = np.asarray(lumper.microstate_mapping_, dtype=int)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder PCCA+ failed: {}".format(exc)) from exc

        memberships = np.zeros((n_states, n_macrostates), dtype=float)
        memberships[np.arange(n_states), mapping] = 1.0
        return memberships

    # -- stationary distribution ------------------------------------------

    def stationary_distribution(self, tpm: np.ndarray) -> np.ndarray:
        _require_msmbuilder()
        matrix = _validated_square(tpm, "tpm")
        try:
            return _stationary_distribution(matrix)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "msmbuilder stationary distribution failed: {}".format(exc)
            ) from exc

    # -- transition path theory -------------------------------------------

    def tpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> Dict[str, Any]:
        _require_msmbuilder()
        from msmbuilder.tpt import net_fluxes, paths as tpt_paths

        matrix = _validated_square(coarse_tpm, "coarse_tpm")
        n_states = matrix.shape[0]
        source = int(source)
        sink = int(sink)
        for label, state in (("source", source), ("sink", sink)):
            if not 0 <= state < n_states:
                raise BackendError(
                    "{} must satisfy 0 <= {} < n_states ({}) (got {})".format(
                        label, label, n_states, state
                    )
                )
        if source == sink:
            raise BackendError(
                "source and sink must differ (both {})".format(source)
            )

        try:
            model = _model_from_tpm(matrix)
            net_flux = np.asarray(
                net_fluxes([source], [sink], model), dtype=float
            )
            total_flux = float(net_flux[source].sum())
            paths, path_fluxes = tpt_paths([source], [sink], net_flux)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder reactive flux failed: {}".format(exc)) from exc

        return {
            "net_flux": net_flux,
            "total_flux": total_flux,
            "paths": [np.asarray(path, dtype=int) for path in paths],
            "path_fluxes": [float(value) for value in path_fluxes],
        }

    # -- mean first passage times -----------------------------------------

    def mfpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> np.ndarray:
        _require_msmbuilder()
        from msmbuilder.tpt import mfpts

        matrix = _validated_square(coarse_tpm, "coarse_tpm")
        n_states = matrix.shape[0]
        source = int(source)
        sink = int(sink)
        for label, state in (("source", source), ("sink", sink)):
            if not 0 <= state < n_states:
                raise BackendError(
                    "{} must satisfy 0 <= {} < n_states ({}) (got {})".format(
                        label, label, n_states, state
                    )
                )

        try:
            result = np.asarray(mfpts(_model_from_tpm(matrix)), dtype=float)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("msmbuilder MFPT computation failed: {}".format(exc)) from exc
        np.fill_diagonal(result, 0.0)
        return result

    # -- GMRQ --------------------------------------------------------------

    def gmrq(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        folds: int,
        score_dim: int,
        seed: int,
        train_fraction: float = 0.5,
    ) -> Dict[str, Any]:
        _require_msmbuilder()
        from msmbuilder.msm import MarkovStateModel

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        folds = int(folds)
        score_dim = int(score_dim)
        train_fraction = float(train_fraction)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))
        if folds < 1:
            raise BackendError("folds must be >= 1 (got {})".format(folds))
        if score_dim < 1:
            raise BackendError("score_dim must be >= 1 (got {})".format(score_dim))
        if not 0.0 < train_fraction < 1.0:
            raise BackendError(
                "train_fraction must satisfy 0 < train_fraction < 1 (got {})".format(
                    train_fraction
                )
            )

        mode, splits = gmrq_splits(trajectories, folds, seed, train_fraction)
        scores: List[float] = []
        for train, test in splits:
            try:
                model = MarkovStateModel(
                    lag_time=lag_frames,
                    reversible_type="mle",
                    n_timescales=int(score_dim) - 1,
                ).fit(train)
                scores.append(float(model.score(test)))
            except Exception:
                scores.append(float("nan"))
        return _gmrq_summary(scores, mode)

"""deeptime implementation of the :class:`~pdb_md.msm.backends.base.Backend`.

License: deeptime is an optional runtime dependency distributed under
LGPL-3.0; it is imported lazily and is never vendored or copied into this
repository.  The core ``pdb-md`` package remains BSD-3-Clause.

deeptime is an optional dependency of the ``msm`` extra.  This module therefore
imports only numpy at module scope and imports deeptime inside each method, so
``import pdb_md.msm.backends`` never requires deeptime.  When the import fails,
the calling method raises :class:`BackendError` with the install hint.

Algorithm notes
---------------
* tICA is fitted once on the list of trajectories, then each trajectory is
  transformed separately (deeptime's ``transform`` cannot handle ragged input)
  and the projections are concatenated.
* KMeans uses deeptime's ``fixed_seed=True``; deeptime's KMeans exposes no
  ``seed`` argument, so the configured seed is intentionally not used for
  K-means.  The in-repository greedy K-centers is fully deterministic and the
  configured seed is only accepted for API symmetry there too.
* ITS uses deeptime's convention: the first timescale is the stationary one and
  is therefore ``inf``; request ``n_eigs`` timescales to obtain ``n_eigs``
  columns.
"""

import importlib.metadata
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..cluster import greedy_kcenters
from ..errors import BackendError
from .base import TransitionModel

#: Install hint shown whenever deeptime is missing.
_INSTALL_HINT = 'pip install "pdb-md[msm]"'


def _require_deeptime() -> Any:
    """Import and return the deeptime package or raise :class:`BackendError`."""

    try:
        import deeptime
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise BackendError(
            "deeptime is required for MSM analysis but is not installed",
            hint=_INSTALL_HINT,
        ) from exc
    return deeptime


def _version() -> Optional[str]:
    try:
        return importlib.metadata.version("deeptime")
    except Exception:  # pragma: no cover - metadata is normally present
        return None


def _dense(matrix: Any) -> np.ndarray:
    """Return a dense ``float`` ndarray, densifying scipy sparse input."""

    if hasattr(matrix, "toarray"):
        matrix = matrix.toarray()
    return np.asarray(matrix, dtype=float)


def _validated_dtrajs(dtrajs: Any) -> List[np.ndarray]:
    """Normalize ``dtrajs`` to a non-empty list of 1-D integer arrays."""

    if isinstance(dtrajs, np.ndarray):
        if dtrajs.ndim == 1:
            dtrajs = [dtrajs]
        else:
            raise BackendError(
                "dtrajs must be a list of 1-D integer arrays, not a "
                "{}-D array".format(dtrajs.ndim)
            )
    if not isinstance(dtrajs, (list, tuple)) or len(dtrajs) == 0:
        raise BackendError("dtrajs must be a non-empty list of 1-D integer arrays")

    normalized: List[np.ndarray] = []
    for index, dtraj in enumerate(dtrajs):
        array = np.asarray(dtraj)
        if array.ndim != 1:
            raise BackendError(
                "dtrajs[{}] must be 1-D (got {} dimensions)".format(
                    index, array.ndim
                )
            )
        if array.size == 0:
            raise BackendError("dtrajs[{}] is empty".format(index))
        if np.issubdtype(array.dtype, np.floating):
            if not np.all(np.isfinite(array)) or not np.all(
                array == np.round(array)
            ):
                raise BackendError(
                    "dtrajs[{}] must contain integer state indices".format(index)
                )
        integer = array.astype(np.intp)
        if integer.min() < 0:
            raise BackendError(
                "dtrajs[{}] contains a negative state index".format(index)
            )
        normalized.append(integer)
    return normalized


def _validated_square(matrix: Any, what: str) -> np.ndarray:
    array = np.asarray(matrix, dtype=float)
    if array.ndim != 2 or array.shape[0] != array.shape[1]:
        raise BackendError(
            "{} must be a square 2-D matrix (got shape {})".format(
                what, array.shape
            )
        )
    return array


class DeeptimeBackend:
    """MSM algorithms backed by deeptime."""

    name = "deeptime"
    mode = "in-process"

    def __init__(self) -> None:
        self.version = _version()

    # -- dimensionality reduction -----------------------------------------

    def _fit_tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Tuple[Any, List[np.ndarray]]:
        """Validate the ragged feature input and fit one tICA model."""

        _require_deeptime()
        from deeptime.decomposition import TICA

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
            model = TICA(lagtime=lag_frames, dim=dim).fit(arrays)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("deeptime tICA failed: {}".format(exc)) from exc
        return model, arrays

    def tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> np.ndarray:
        """Fit tICA and return the concatenated ``(n_frames, dim)`` projection."""

        model, arrays = self._fit_tica(features, lag_frames, dim)
        try:
            projected = [np.asarray(model.transform(array)) for array in arrays]
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("deeptime tICA failed: {}".format(exc)) from exc
        return np.concatenate(projected, axis=0)

    def tica_diagnostics(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Dict[str, Any]:
        """Return tICA singular values from the same input contract as ``tica``."""

        model, _ = self._fit_tica(features, lag_frames, dim)
        return {"singular_values": np.asarray(model.fetch_model().singular_values)}

    # -- clustering --------------------------------------------------------

    def cluster(
        self,
        projection: np.ndarray,
        method: str,
        n_microstates: int,
        seed: int,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Cluster a 2-D projection, returning ``(labels, centers)``."""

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
            try:
                return greedy_kcenters(points, n_microstates, seed)
            except ValueError as exc:
                raise BackendError(str(exc)) from exc

        if method == "kmeans":
            _require_deeptime()
            from deeptime.clustering import KMeans

            try:
                estimator = KMeans(
                    n_clusters=n_microstates, fixed_seed=True
                ).fit(points)
                labels = np.asarray(estimator.transform(points), dtype=np.intp)
                centers = np.asarray(
                    estimator.fetch_model().cluster_centers, dtype=float
                )
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError("deeptime KMeans failed: {}".format(exc)) from exc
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
        """Estimate a microstate MSM from discrete trajectories."""

        _require_deeptime()
        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))

        try:
            count_model = TransitionCountEstimator(
                lagtime=lag_frames, count_mode="sliding"
            ).fit_fetch(trajectories)
            model = MaximumLikelihoodMSM(reversible=bool(reversible)).fit_fetch(
                count_model
            )
            counts = _dense(count_model.count_matrix)
            tpm = np.asarray(model.transition_matrix, dtype=float)
            # Non-reversible MSMs can expose complex eigenvalues with a
            # numerically negligible imaginary part; keep only the real part.
            eigenvalues = np.real(np.asarray(model.eigenvalues()))
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("deeptime MSM estimation failed: {}".format(exc)) from exc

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
        """Return implied timescales, shape ``(len(lags), n_eigs)``, in frames.

        Each row holds the timescales of an MSM estimated at that lag.  A row is
        all ``NaN`` when the MSM cannot be estimated (e.g. the lag is too long
        for the data); deeptime's first timescale is the stationary one, so a
        finite value appears from the second column onwards.
        """

        _require_deeptime()
        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM
        from deeptime.markov.tools.analysis import timescales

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
                count_model = TransitionCountEstimator(
                    lagtime=lag, count_mode="sliding"
                ).fit_fetch(trajectories)
                model = MaximumLikelihoodMSM(reversible=True).fit_fetch(count_model)
                values = np.asarray(
                    timescales(model.transition_matrix, tau=lag, k=n_eigs),
                    dtype=float,
                )
            except Exception:
                # Leave the whole row as NaN: this lag has no estimable MSM.
                continue
            width = min(n_eigs, values.size)
            result[row, :width] = values[:width]
        return result

    # -- Chapman-Kolmogorov ------------------------------------------------

    def ck(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        ck_lags: List[int],
        n_states: int,
    ) -> Dict[str, Any]:
        """Run a Chapman-Kolmogorov test and return its curves.

        ``ck_lags`` are multiples of ``lag_frames``.  With
        ``include_lag0=True`` the result has ``len(ck_lags) + 1`` lag rows: the
        leading row is the identity / lag-zero reference.  The returned dict has
        ``lagtimes`` (frames), ``estimates`` and ``predictions`` of shape
        ``(len(ck_lags) + 1, n_states, n_states)``, plus ``errors`` =
        ``|estimates - predictions|``.  All three arrays are real: deeptime can
        carry negligible imaginary parts, which are discarded explicitly.
        """

        _require_deeptime()
        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        n_states = int(n_states)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))
        if n_states < 1:
            raise BackendError("n_states must be >= 1 (got {})".format(n_states))
        if not isinstance(ck_lags, (list, tuple)) or not ck_lags:
            raise BackendError("ck_lags must be a non-empty list of integers")

        try:
            models = []
            for multiple in ck_lags:
                multiple = int(multiple)
                if multiple < 1:
                    raise BackendError(
                        "ck_lags entries must be >= 1 (got {})".format(multiple)
                    )
                count_model = TransitionCountEstimator(
                    lagtime=lag_frames * multiple, count_mode="sliding"
                ).fit_fetch(trajectories)
                models.append(
                    MaximumLikelihoodMSM(reversible=True).fit_fetch(count_model)
                )
            models.sort(key=lambda model: model.lagtime)
            result = models[0].ck_test(
                models, n_metastable_sets=n_states, include_lag0=True
            )
            lagtimes = np.asarray(result.lagtimes, dtype=int)
            estimates = np.real(np.asarray(result.estimates))
            predictions = np.real(np.asarray(result.predictions))
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "deeptime Chapman-Kolmogorov test failed: {}".format(exc)
            ) from exc

        return {
            "lagtimes": lagtimes,
            "estimates": estimates,
            "predictions": predictions,
            "errors": np.abs(estimates - predictions),
        }

    # -- PCCA+ -------------------------------------------------------------

    def pcca(self, tpm: np.ndarray, n_macrostates: int) -> np.ndarray:
        """Return PCCA+ memberships of shape ``(n_states, n_macrostates)``."""

        _require_deeptime()
        from deeptime.markov import pcca as deeptime_pcca

        matrix = _validated_square(tpm, "tpm")
        n_macrostates = int(n_macrostates)
        if n_macrostates < 1 or n_macrostates > matrix.shape[0]:
            raise BackendError(
                "n_macrostates must satisfy 1 <= n_macrostates <= n_states "
                "(got {} for {} states)".format(n_macrostates, matrix.shape[0])
            )

        try:
            model = deeptime_pcca(matrix, n_macrostates)
            memberships = np.asarray(model.memberships, dtype=float)
        except AssertionError as exc:
            raise BackendError(
                "deeptime PCCA+ failed (degenerate spectrum): {}".format(exc)
            ) from exc
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("deeptime PCCA+ failed: {}".format(exc)) from exc
        return memberships

    # -- stationary distribution ------------------------------------------

    def stationary_distribution(self, tpm: np.ndarray) -> np.ndarray:
        """Return the stationary distribution of ``tpm``, cast to real."""

        _require_deeptime()
        from deeptime.markov.tools.analysis import (
            stationary_distribution as deeptime_stationary,
        )

        matrix = _validated_square(tpm, "tpm")
        try:
            pi = deeptime_stationary(matrix)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "deeptime stationary distribution failed: {}".format(exc)
            ) from exc
        return np.real(np.asarray(pi, dtype=float))

    # -- transition path theory -------------------------------------------

    def tpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> Dict[str, Any]:
        """Return reactive fluxes and pathways between ``source`` and ``sink``.

        The dict contains ``net_flux`` (``(n_states, n_states)`` matrix),
        ``total_flux`` (float), ``paths`` (list of integer state arrays) and
        ``path_fluxes`` (one float per path).
        """

        _require_deeptime()
        from deeptime.markov import reactive_flux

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
            flux = reactive_flux(matrix, [source], [sink])
            net_flux = _dense(flux.net_flux)
            total_flux = float(flux.total_flux)
            paths, path_fluxes = flux.pathways()
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "deeptime reactive flux failed: {}".format(exc)
            ) from exc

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
        """Return the full mean-first-passage-time matrix.

        ``matrix[origin, target]`` is the MFPT from ``origin`` to ``target`` in
        units of ``tau=1`` step, with the diagonal fixed to zero.  ``source``
        and ``sink`` are validated for protocol symmetry even though the full
        matrix is returned.
        """

        _require_deeptime()
        from deeptime.markov.tools.analysis import mfpt as deeptime_mfpt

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

        result = np.zeros((n_states, n_states), dtype=float)
        try:
            for origin in range(n_states):
                for target in range(n_states):
                    if origin == target:
                        continue
                    result[origin, target] = float(
                        deeptime_mfpt(matrix, target=target, origin=origin, tau=1)
                    )
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("deeptime MFPT computation failed: {}".format(exc)) from exc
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
        """Return a held-out eigenvalue score summary.

        This is a re-implementation of the idea behind MSMBuilder's GMRQ
        (generalized matrix Rayleigh quotient), not the exact MSMBuilder
        estimator: for each cross-validation fold an MSM is estimated on the
        training data and on the held-out data, using the same state space; the
        fold score is the sum of the ``score_dim`` largest eigenvalues of the
        **test** MSM (the leading stationary eigenvalue ``1`` is included, as
        in MSMBuilder's convention).  The exact definition is documented by the
        methodology task.

        ``train_fraction`` controls the train/test split:

        * ``mode="trajectory"`` with two or more trajectories: each fold
          randomly permutes the trajectory indices ``seed``-deterministically
          and assigns ``round(train_fraction * n_trajectories)`` of them to the
          train set, the rest to the test set.  Both sides must be non-empty;
          otherwise :class:`BackendError` is raised.
        * ``mode="block"`` with a single trajectory: the frame axis is cut at
          ``round(train_fraction * n_frames)``.  The frames before the cut form
          the contiguous training set; the frames after it are split into
          ``folds`` contiguous test blocks, each used once as the held-out set.

        Returns ``{"scores": [...], "mean": float, "std": float, "mode": str}``.
        """

        _require_deeptime()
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

        n_states = max(int(np.max(trajectory)) for trajectory in trajectories) + 1
        rng = np.random.default_rng(int(seed))
        scores: List[float] = []

        if len(trajectories) >= 2:
            mode = "trajectory"
            n_trajectories = len(trajectories)
            n_train = int(np.rint(train_fraction * n_trajectories))
            if n_train < 1 or n_train >= n_trajectories:
                raise BackendError(
                    "train_fraction={} leaves an empty train or test split for "
                    "{} trajectories".format(train_fraction, n_trajectories)
                )
            for _ in range(folds):
                permutation = rng.permutation(n_trajectories)
                train = [trajectories[i] for i in permutation[:n_train]]
                test = [trajectories[i] for i in permutation[n_train:]]
                scores.append(
                    self._held_out_score(
                        train, test, lag_frames, n_states, score_dim
                    )
                )
        else:
            mode = "block"
            trajectory = trajectories[0]
            cut = int(np.rint(train_fraction * trajectory.size))
            if cut < 1 or cut >= trajectory.size:
                raise BackendError(
                    "train_fraction={} leaves an empty train or test split for a "
                    "trajectory of {} frames".format(
                        train_fraction, trajectory.size
                    )
                )
            train = [trajectory[:cut]]
            test_portion = trajectory[cut:]
            if test_portion.size < folds:
                raise BackendError(
                    "the held-out portion has {} frames, too few for {} test "
                    "blocks".format(test_portion.size, folds)
                )
            for block in np.array_split(test_portion, folds):
                scores.append(
                    self._held_out_score(
                        train, [block], lag_frames, n_states, score_dim
                    )
                )

        finite = [score for score in scores if np.isfinite(score)]
        mean = float(np.mean(finite)) if finite else float("nan")
        std = float(np.std(finite)) if finite else float("nan")
        return {
            "scores": [float(score) for score in scores],
            "mean": mean,
            "std": std,
            "mode": mode,
        }

    @staticmethod
    def _held_out_score(
        train: List[np.ndarray],
        test: List[np.ndarray],
        lag_frames: int,
        n_states: int,
        score_dim: int,
    ) -> float:
        """Score one fold as the sum of the top test-MSM eigenvalues."""

        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM

        def build(trajectories: List[np.ndarray]) -> Any:
            counts = TransitionCountEstimator(
                lagtime=lag_frames, count_mode="sliding", n_states=n_states
            ).fit_fetch(trajectories)
            return MaximumLikelihoodMSM(
                reversible=True, allow_disconnected=True
            ).fit_fetch(counts)

        try:
            build(train)  # train MSM shares the state space; not used for scoring
            test_model = build(test)
            eigenvalues = np.sort(
                np.real(np.asarray(test_model.eigenvalues()))
            )[::-1]
        except Exception:
            return float("nan")
        return float(np.sum(eigenvalues[:score_dim]))

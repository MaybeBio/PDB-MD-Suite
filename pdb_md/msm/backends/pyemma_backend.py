"""PyEMMA implementation of the :class:`~pdb_md.msm.backends.base.Backend`.

PyEMMA is an optional dependency and is imported lazily inside each method, so
``import pdb_md.msm.backends`` never requires it.  A missing installation
raises :class:`~pdb_md.msm.errors.BackendError` with an install hint.

Conventions kept identical to the deeptime backend
--------------------------------------------------
* ``features`` / ``dtrajs`` are always lists of per-trajectory arrays.
* ``tica`` returns one concatenated projection.
* ``its`` rows are in frames and column 0 is the stationary (infinite)
  timescale, which the stage layer drops; PyEMMA itself excludes the
  stationary process, so it is prepended here.
* ``pcca`` and ``tpt``/``mfpt``/``stationary_distribution`` operate on a
  transition matrix via :func:`pyemma.msm.markov_model`.
* GMRQ reuses the held-out eigenvalue approximation: per fold, an MSM is
  estimated on the training trajectories and scored as the sum of the
  ``score_dim`` largest eigenvalues of the MSM estimated on the held-out
  trajectories.
"""

import importlib.metadata
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..cluster import greedy_kcenters
from ..errors import BackendError
from .base import TransitionModel
from .deeptime_backend import _dense, _validated_dtrajs, _validated_square

#: Install hint shown whenever PyEMMA is missing.
_INSTALL_HINT = "pip install pyemma"


def _require_pyemma() -> Any:
    """Import and return the ``pyemma`` package or raise :class:`BackendError`."""

    try:
        import pyemma
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise BackendError(
            "pyemma is required for the pyemma MSM backend but is not installed",
            hint=_INSTALL_HINT,
        ) from exc
    return pyemma


def _version() -> Optional[str]:
    try:
        return importlib.metadata.version("pyemma")
    except Exception:  # pragma: no cover - metadata is normally present
        return None


def gmrq_splits(
    trajectories: List[np.ndarray],
    folds: int,
    seed: int,
    train_fraction: float,
) -> Tuple[str, List[Tuple[List[np.ndarray], List[np.ndarray]]]]:
    """Build the train/test splits shared by the GMRQ implementations.

    The split rules mirror the deeptime backend exactly: with two or more
    trajectories each fold permutes the trajectory indices and assigns
    ``round(train_fraction * n)`` to the train side; with a single trajectory
    the frames before the cut form the train set and the remainder is split
    into ``folds`` contiguous test blocks.
    """

    trajectories = list(trajectories)
    rng = np.random.default_rng(int(seed))
    splits: List[Tuple[List[np.ndarray], List[np.ndarray]]] = []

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
            splits.append((train, test))
        return mode, splits

    mode = "block"
    trajectory = trajectories[0]
    cut = int(np.rint(train_fraction * trajectory.size))
    if cut < 1 or cut >= trajectory.size:
        raise BackendError(
            "train_fraction={} leaves an empty train or test split for a "
            "trajectory of {} frames".format(train_fraction, trajectory.size)
        )
    train = [trajectory[:cut]]
    test_portion = trajectory[cut:]
    if test_portion.size < folds:
        raise BackendError(
            "the held-out portion has {} frames, too few for {} test "
            "blocks".format(test_portion.size, folds)
        )
    for block in np.array_split(test_portion, folds):
        splits.append((train, [block]))
    return mode, splits


def _gmrq_summary(scores: List[float], mode: str) -> Dict[str, Any]:
    finite = [score for score in scores if np.isfinite(score)]
    return {
        "scores": [float(score) for score in scores],
        "mean": float(np.mean(finite)) if finite else float("nan"),
        "std": float(np.std(finite)) if finite else float("nan"),
        "mode": mode,
    }


def expected_n_states(trajectories: List[np.ndarray]) -> int:
    """Return ``max(label) + 1`` across the integer trajectories."""

    maxima = [
        int(np.max(np.asarray(trajectory)))
        for trajectory in trajectories
        if np.asarray(trajectory).size
    ]
    return max(maxima) + 1 if maxima else 0


class PyEMMABackend:
    """MSM algorithms backed by PyEMMA."""

    name = "pyemma"
    mode = "in-process"

    def __init__(self) -> None:
        self.version = _version()

    # -- dimensionality reduction -----------------------------------------

    def _fit_tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Any:
        _require_pyemma()
        from pyemma.coordinates import tica as pyemma_tica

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
            return pyemma_tica(data=arrays, lag=lag_frames, dim=dim)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma tICA failed: {}".format(exc)) from exc

    def tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> np.ndarray:
        model = self._fit_tica(features, lag_frames, dim)
        try:
            projected = [np.asarray(output) for output in model.get_output()]
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma tICA failed: {}".format(exc)) from exc
        return np.concatenate(projected, axis=0)

    def tica_diagnostics(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Dict[str, Any]:
        model = self._fit_tica(features, lag_frames, dim)
        return {"singular_values": np.asarray(model.eigenvalues, dtype=float)}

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
            # PyEMMA has no fixed-k K-centers; the in-repo greedy variant is
            # deterministic and is shared with the deeptime backend.
            try:
                return greedy_kcenters(points, n_microstates, seed)
            except ValueError as exc:
                raise BackendError(str(exc)) from exc

        if method == "kmeans":
            _require_pyemma()
            from pyemma.coordinates import cluster_kmeans

            try:
                clustering = cluster_kmeans(
                    data=points, k=n_microstates, fixed_seed=True
                )
                labels = np.concatenate(
                    [np.asarray(dtraj, dtype=np.intp) for dtraj in clustering.dtrajs]
                )
                centers = np.asarray(clustering.clustercenters, dtype=float)
            except BackendError:
                raise
            except Exception as exc:
                raise BackendError("pyemma KMeans failed: {}".format(exc)) from exc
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
        _require_pyemma()
        from pyemma.msm import estimate_markov_model

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))

        try:
            # PyEMMA only implements ``connectivity="largest"`` (the default);
            # the post-fit guard below turns any engine-side trimming into an
            # explicit error instead of silently misindexing state_map/centers.
            model = estimate_markov_model(
                trajectories,
                lag=lag_frames,
                reversible=bool(reversible),
            )
            counts = _dense(model.count_matrix_active)
            tpm = np.asarray(model.transition_matrix, dtype=float)
            eigenvalues = np.real(np.asarray(model.eigenvalues())).astype(float)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma MSM estimation failed: {}".format(exc)) from exc

        n_expected = expected_n_states(trajectories)
        if tpm.shape[0] != n_expected:
            raise BackendError(
                "pyemma returned an MSM with {} states but the discretization "
                "has {} states; engine-side trimming removed microstates. "
                "Re-cluster with a larger n_microstates or use a longer lag.".format(
                    tpm.shape[0], n_expected
                )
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
        _require_pyemma()
        from pyemma.msm import timescales_msm

        trajectories = _validated_dtrajs(dtrajs)
        if not isinstance(lag_frames_list, (list, tuple)) or not lag_frames_list:
            raise BackendError("lag_frames_list must be a non-empty list of integers")
        lags = [int(lag) for lag in lag_frames_list]
        n_eigs = int(n_eigs)
        if n_eigs < 1:
            raise BackendError("n_eigs must be >= 1 (got {})".format(n_eigs))

        result = np.full((len(lags), n_eigs), np.nan, dtype=float)
        positive = [lag for lag in lags if lag >= 1]
        if not positive:
            return result

        try:
            implied = timescales_msm(
                trajectories,
                lags=sorted(set(positive)),
                nits=max(1, n_eigs - 1),
                show_progress=False,
            )
            successful_lags = np.asarray(implied.lags, dtype=int)
            values = np.asarray(implied.timescales, dtype=float)
        except RuntimeError as exc:
            # ``timescales_msm`` reports "Estimation has failed at ALL
            # lagtimes" as a RuntimeError; that is a data limitation, not a
            # backend fault, so return the all-NaN rows expected per lag.
            if "failed at ALL lagtimes" in str(exc):
                return result
            raise BackendError(
                "pyemma implied timescales failed: {}".format(exc)
            ) from exc
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "pyemma implied timescales failed: {}".format(exc)
            ) from exc

        # ``timescales_msm`` drops lags it cannot estimate and sorts the rest;
        # map each successful lag back onto the caller's row order.  Column 0 is
        # the stationary (infinite) timescale, which the stage layer drops.
        position = {int(lag): row for row, lag in enumerate(successful_lags)}
        for row, lag in enumerate(lags):
            index = position.get(lag)
            if index is None:
                continue
            result[row, 0] = np.inf
            width = min(values.shape[1] if values.ndim == 2 else 0, n_eigs - 1)
            if width > 0:
                result[row, 1 : 1 + width] = values[index, :width]
        return result

    # -- Chapman-Kolmogorov ------------------------------------------------

    def ck(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        ck_lags: List[int],
        n_states: int,
    ) -> Dict[str, Any]:
        _require_pyemma()
        from pyemma.msm import estimate_markov_model

        trajectories = _validated_dtrajs(dtrajs)
        lag_frames = int(lag_frames)
        n_states = int(n_states)
        if lag_frames < 1:
            raise BackendError("lag_frames must be >= 1 (got {})".format(lag_frames))
        if n_states < 1:
            raise BackendError("n_states must be >= 1 (got {})".format(n_states))
        if not isinstance(ck_lags, (list, tuple)) or not ck_lags:
            raise BackendError("ck_lags must be a non-empty list of integers")
        multiples = []
        for multiple in ck_lags:
            multiple = int(multiple)
            if multiple < 1:
                raise BackendError(
                    "ck_lags entries must be >= 1 (got {})".format(multiple)
                )
            multiples.append(multiple)

        try:
            model = estimate_markov_model(
                trajectories, lag=lag_frames, reversible=True
            )
            ck = model.cktest(
                nsets=n_states,
                mlags=np.asarray([0] + multiples, dtype=int),
                show_progress=False,
            )
            lagtimes = np.asarray(ck.lagtimes, dtype=int)
            estimates = np.real(np.asarray(ck.estimates, dtype=float))
            predictions = np.real(np.asarray(ck.predictions, dtype=float))
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "pyemma Chapman-Kolmogorov test failed: {}".format(exc)
            ) from exc

        return {
            "lagtimes": lagtimes,
            "estimates": estimates,
            "predictions": predictions,
            "errors": np.abs(estimates - predictions),
        }

    # -- PCCA+ -------------------------------------------------------------

    def pcca(self, tpm: np.ndarray, n_macrostates: int) -> np.ndarray:
        _require_pyemma()
        from pyemma.msm import markov_model

        matrix = _validated_square(tpm, "tpm")
        n_macrostates = int(n_macrostates)
        if n_macrostates < 1 or n_macrostates > matrix.shape[0]:
            raise BackendError(
                "n_macrostates must satisfy 1 <= n_macrostates <= n_states "
                "(got {} for {} states)".format(n_macrostates, matrix.shape[0])
            )
        try:
            model = markov_model(matrix)
            memberships = np.asarray(
                model.pcca(n_macrostates).memberships, dtype=float
            )
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma PCCA+ failed: {}".format(exc)) from exc
        return memberships

    # -- stationary distribution ------------------------------------------

    def stationary_distribution(self, tpm: np.ndarray) -> np.ndarray:
        _require_pyemma()
        from pyemma.msm import markov_model

        matrix = _validated_square(tpm, "tpm")
        try:
            pi = np.asarray(markov_model(matrix).stationary_distribution)
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError(
                "pyemma stationary distribution failed: {}".format(exc)
            ) from exc
        return np.real(pi.astype(float))

    # -- transition path theory -------------------------------------------

    def tpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> Dict[str, Any]:
        _require_pyemma()
        from pyemma.msm import markov_model, tpt as pyemma_tpt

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
            flux = pyemma_tpt(markov_model(matrix), [source], [sink])
            net_flux = _dense(flux.net_flux)
            total_flux = float(flux.total_flux)
            paths, path_fluxes = flux.pathways()
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma reactive flux failed: {}".format(exc)) from exc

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
        _require_pyemma()
        from pyemma.msm import markov_model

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
            model = markov_model(matrix)
            for origin in range(n_states):
                for target in range(n_states):
                    if origin == target:
                        continue
                    result[origin, target] = float(model.mfpt(origin, target))
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("pyemma MFPT computation failed: {}".format(exc)) from exc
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
        _require_pyemma()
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
        scores = [
            self._held_out_score(train, test, lag_frames, score_dim)
            for train, test in splits
        ]
        return _gmrq_summary(scores, mode)

    @staticmethod
    def _held_out_score(
        train: List[np.ndarray],
        test: List[np.ndarray],
        lag_frames: int,
        score_dim: int,
    ) -> float:
        from pyemma.msm import estimate_markov_model

        try:
            estimate_markov_model(train, lag=lag_frames, reversible=True)
            test_model = estimate_markov_model(test, lag=lag_frames, reversible=True)
            eigenvalues = np.sort(
                np.real(np.asarray(test_model.eigenvalues())).astype(float)
            )[::-1]
        except Exception:
            return float("nan")
        return float(np.sum(eigenvalues[:score_dim]))

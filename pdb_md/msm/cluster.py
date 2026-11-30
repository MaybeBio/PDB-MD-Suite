"""Deterministic greedy K-centers clustering.

The algorithm is the classic farthest-point heuristic used for MSM
discretization:

1. the first center is the point nearest the global mean (ties -> lowest index);
2. each subsequent center is the point farthest from the set of centers chosen
   so far (ties -> lowest index);
3. every point is labelled with its nearest center (ties -> lowest center).

The result is fully deterministic.  ``seed`` is accepted for API symmetry with
the other clustering methods but is never used: no randomness is involved.
"""

from typing import Tuple

import numpy as np


def _as_points(X: np.ndarray) -> np.ndarray:
    points = np.asarray(X, dtype=float)
    if points.ndim != 2:
        raise ValueError(
            "greedy_kcenters expects a 2-D (n_samples, n_features) array "
            "(got {} dimension(s))".format(points.ndim)
        )
    if points.shape[0] == 0:
        raise ValueError("greedy_kcenters requires at least one sample")
    return points


def greedy_kcenters(
    X: np.ndarray, k: int, seed: int = 0
) -> Tuple[np.ndarray, np.ndarray]:
    """Cluster ``X`` into ``k`` centers with the greedy farthest-point rule.

    Parameters
    ----------
    X
        ``(n_samples, n_features)`` array of points.
    k
        Number of centers to select; must satisfy ``1 <= k <= n_samples``.
    seed
        Accepted for API symmetry only; the algorithm is deterministic and
        does not draw random numbers.

    Returns
    -------
    labels : np.ndarray of int
        Shape ``(n_samples,)``; index of the nearest center for each point.
    centers : np.ndarray of float
        Shape ``(k, n_features)``; selected centers in selection order.
    """

    points = _as_points(X)
    n_samples = int(points.shape[0])
    k = int(k)
    if k < 1:
        raise ValueError("k must be >= 1 (got {})".format(k))
    if k > n_samples:
        raise ValueError(
            "k must not exceed the number of samples (got k={} for {} samples)".format(
                k, n_samples
            )
        )

    # First center: nearest the global mean; np.argmin resolves ties to the
    # lowest index.
    mean = points.mean(axis=0)
    first = int(np.argmin(np.linalg.norm(points - mean, axis=1)))

    # Running state, both O(N): squared distance to the nearest center chosen
    # so far, and that center's position in the selection order.  Only each
    # newly selected center's distances are computed, so no (N, k, dim) cube is
    # ever allocated.
    min_sq_distance = np.sum((points - points[first]) ** 2, axis=1)
    nearest = np.zeros(n_samples, dtype=np.intp)
    chosen = [first]

    while len(chosen) < k:
        candidates = min_sq_distance.copy()
        # Never select an already-chosen point; among the rest, the largest
        # distance wins and np.argmax resolves ties to the lowest index.
        candidates[chosen] = -np.inf
        next_center = int(np.argmax(candidates))
        center_index = len(chosen)
        chosen.append(next_center)
        sq_distance = np.sum((points - points[next_center]) ** 2, axis=1)
        closer = sq_distance < min_sq_distance
        min_sq_distance[closer] = sq_distance[closer]
        nearest[closer] = center_index

    centers = points[chosen].astype(float, copy=True)
    return nearest, centers

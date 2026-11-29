"""Tests for the deterministic greedy K-centers implementation.

``greedy_kcenters`` lives in :mod:`pdb_md.msm.cluster` and only needs numpy, so
these tests never import deeptime.
"""

import numpy as np

from pdb_md.msm.cluster import greedy_kcenters


SQUARE = np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]])


def test_greedy_kcenters_on_square():
    labels, centers = greedy_kcenters(SQUARE, k=2, seed=0)
    assert len(np.unique(labels)) == 2
    assert centers.shape == (2, 2)


def test_greedy_kcenters_is_deterministic():
    a = greedy_kcenters(SQUARE, 3, seed=0)
    b = greedy_kcenters(SQUARE, 3, seed=0)
    assert np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1])


def test_greedy_kcenters_first_center_is_nearest_the_mean():
    # Symmetric points: all tie for nearest the mean, so the lowest index wins.
    labels, centers = greedy_kcenters(SQUARE, k=1, seed=0)
    assert np.array_equal(centers, SQUARE[:1])
    assert np.all(labels == 0)


def test_greedy_kcenters_picks_farthest_point_next():
    labels, centers = greedy_kcenters(SQUARE, k=2, seed=0)
    # First center is corner 0; the farthest corner is corner 3.
    assert np.array_equal(centers[0], SQUARE[0])
    assert np.array_equal(centers[1], SQUARE[3])


def test_greedy_kcenters_labels_are_nearest_center():
    labels, centers = greedy_kcenters(SQUARE, k=2, seed=0)
    distances = np.linalg.norm(SQUARE[:, None, :] - centers[None, :, :], axis=2)
    assert np.array_equal(labels, np.argmin(distances, axis=1))


def test_greedy_kcenters_returns_int_labels_and_float_centers():
    labels, centers = greedy_kcenters(SQUARE, k=2, seed=0)
    assert labels.dtype.kind == "i"
    assert centers.dtype.kind == "f"

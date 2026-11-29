"""Tests for the pluggable MSM backend protocol and the deeptime backend.

Every test that needs deeptime calls ``pytest.importorskip("deeptime")`` *inside*
the test (never at module scope), so ``tests/msm`` still collects on a core
install without the optional ``msm`` extra.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from pdb_md.msm.backends import DeeptimeBackend, get_backend
from pdb_md.msm.backends.base import TransitionModel
from pdb_md.msm.errors import BackendError


#: A well-behaved, non-degenerate three-state transition matrix.
THREE_STATE_TPM = np.array(
    [
        [0.9, 0.1, 0.0],
        [0.1, 0.8, 0.1],
        [0.0, 0.1, 0.9],
    ]
)


def _chain_dtraj(seed=0, n_frames=1200):
    """Sample a three-state Markov chain that visits all three states."""

    rng = np.random.default_rng(seed)
    states = np.empty(n_frames, dtype=int)
    states[0] = 0
    for index in range(1, n_frames):
        states[index] = rng.choice(3, p=THREE_STATE_TPM[states[index - 1]])
    return states


# ---------------------------------------------------------------------------
# deeptime MSM
# ---------------------------------------------------------------------------


def test_deeptime_msm_two_state_eigenvalues():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    tm = be.msm([np.array([0, 1] * 500)], lag_frames=1, reversible=True)
    assert tm.tpm.shape == (2, 2)
    assert np.isclose(abs(tm.eigenvalues[1]), 1.0, atol=0.15)


def test_transition_model_fields_are_arrays():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    tm = be.msm([_chain_dtraj()], lag_frames=1, reversible=True)
    assert isinstance(tm, TransitionModel)
    assert isinstance(tm.counts, np.ndarray)
    assert isinstance(tm.tpm, np.ndarray)
    assert isinstance(tm.eigenvalues, np.ndarray)
    assert tm.counts.shape == tm.tpm.shape
    assert tm.lag_frames == 1


def test_msm_non_reversible_eigenvalues_are_real():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    tm = be.msm([_chain_dtraj()], lag_frames=1, reversible=False)
    assert np.isrealobj(tm.eigenvalues)


# ---------------------------------------------------------------------------
# Chapman-Kolmogorov
# ---------------------------------------------------------------------------


def test_ck_returns_lag_zero_prefixed_curves():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    ck_lags = [1, 2, 3]
    result = be.ck([_chain_dtraj()], lag_frames=1, ck_lags=ck_lags, n_states=2)
    assert set(result) == {"lagtimes", "estimates", "predictions", "errors"}
    # include_lag0=True prefixes the estimate/prediction rows with lag zero.
    expected_rows = len(ck_lags) + 1
    for key in ("estimates", "predictions", "errors"):
        assert result[key].shape == (expected_rows, 2, 2)
        assert np.isrealobj(result[key])
    assert result["lagtimes"].shape == (expected_rows,)
    assert result["lagtimes"][0] == 0
    assert np.allclose(
        result["errors"],
        np.abs(result["estimates"] - result["predictions"]),
    )


# ---------------------------------------------------------------------------
# tICA
# ---------------------------------------------------------------------------


def test_tica_on_ragged_trajectories_concatenates():
    pytest.importorskip("deeptime")
    rng = np.random.default_rng(0)
    first = rng.normal(size=(120, 5))
    second = rng.normal(size=(80, 5))
    be = DeeptimeBackend()
    projection = be.tica([first, second], lag_frames=2, dim=3)
    assert projection.shape == (200, 3)


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------


def test_kmeans_cluster_returns_labels_and_centers_of_right_shape():
    pytest.importorskip("deeptime")
    rng = np.random.default_rng(0)
    projection = np.vstack(
        [rng.normal(0.0, 0.1, size=(40, 2)), rng.normal(5.0, 0.1, size=(40, 2))]
    )
    be = DeeptimeBackend()
    labels, centers = be.cluster(projection, "kmeans", n_microstates=2, seed=0)
    assert labels.shape == (80,)
    assert labels.dtype.kind == "i"
    assert centers.shape == (2, 2)
    assert len(np.unique(labels)) == 2


def test_kcenters_cluster_uses_in_repo_greedy():
    projection = np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]])
    be = DeeptimeBackend()
    labels, centers = be.cluster(projection, "kcenters", n_microstates=2, seed=0)
    assert labels.shape == (4,)
    assert centers.shape == (2, 2)
    assert len(np.unique(labels)) == 2


def test_cluster_rejects_unknown_method():
    be = DeeptimeBackend()
    projection = np.zeros((4, 2))
    with pytest.raises(BackendError, match="method"):
        be.cluster(projection, "bogus", n_microstates=2, seed=0)


# ---------------------------------------------------------------------------
# ITS
# ---------------------------------------------------------------------------


def test_its_returns_2d_with_at_least_one_finite_row():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    its = be.its([_chain_dtraj()], [1, 2, 3], n_eigs=2)
    assert its.shape == (3, 2)
    assert np.isfinite(its).any()


def test_its_marks_unestimable_lag_as_nan_row():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    # A lag longer than the trajectory leaves no transition counts, so the
    # MSM cannot be estimated at that lag.
    its = be.its([_chain_dtraj()], [1, 2000], n_eigs=2)
    assert its.shape == (2, 2)
    assert np.isnan(its[1]).all()


# ---------------------------------------------------------------------------
# PCCA
# ---------------------------------------------------------------------------


def test_pcca_memberships_rows_sum_to_one():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    memberships = be.pcca(THREE_STATE_TPM, n_macrostates=2)
    assert memberships.shape == (3, 2)
    assert np.allclose(memberships.sum(axis=1), 1.0)


def test_stationary_distribution_is_real_and_sums_to_one():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    pi = be.stationary_distribution(THREE_STATE_TPM)
    assert pi.shape == (3,)
    assert np.isrealobj(pi)
    assert np.isclose(pi.sum(), 1.0)
    assert np.allclose(pi @ THREE_STATE_TPM, pi)


# ---------------------------------------------------------------------------
# TPT
# ---------------------------------------------------------------------------


def test_tpt_returns_net_flux_matrix_and_pathways():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    result = be.tpt(THREE_STATE_TPM, source=0, sink=2)
    assert np.asarray(result["net_flux"]).shape == (3, 3)
    assert result["total_flux"] > 0.0
    assert len(result["paths"]) >= 1
    assert len(result["paths"]) == len(result["path_fluxes"])
    assert sum(result["path_fluxes"]) > 0.0


# ---------------------------------------------------------------------------
# MFPT
# ---------------------------------------------------------------------------


def test_mfpt_matrix_has_zero_diagonal():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    matrix = be.mfpt(THREE_STATE_TPM, source=0, sink=2)
    assert matrix.shape == (3, 3)
    assert np.allclose(np.diag(matrix), 0.0)
    off_diagonal = matrix[~np.eye(3, dtype=bool)]
    assert np.all(off_diagonal > 0.0)


# ---------------------------------------------------------------------------
# GMRQ
# ---------------------------------------------------------------------------


def test_gmrq_trajectory_mode_returns_summary():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    dtrajs = [_chain_dtraj(seed=seed) for seed in range(4)]
    result = be.gmrq(dtrajs, lag_frames=1, folds=3, score_dim=3, seed=0)
    assert result["mode"] == "trajectory"
    assert len(result["scores"]) == 3
    assert isinstance(result["mean"], float)
    assert isinstance(result["std"], float)


def test_gmrq_single_trajectory_uses_block_split():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    result = be.gmrq([_chain_dtraj()], lag_frames=1, folds=3, score_dim=3, seed=0)
    assert result["mode"] == "block"
    assert len(result["scores"]) == 3


def test_gmrq_honours_non_default_train_fraction():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    dtrajs = [_chain_dtraj(seed=seed) for seed in range(4)]
    result = be.gmrq(
        dtrajs,
        lag_frames=1,
        folds=2,
        score_dim=3,
        seed=0,
        train_fraction=0.75,
    )
    assert result["mode"] == "trajectory"
    assert len(result["scores"]) == 2
    assert np.isfinite(result["mean"])


def test_gmrq_rejects_train_fraction_that_empties_a_split():
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    with pytest.raises(BackendError, match="train_fraction"):
        be.gmrq(
            [_chain_dtraj(), _chain_dtraj()],
            lag_frames=1,
            folds=2,
            score_dim=2,
            seed=0,
            train_fraction=0.9,
        )


@pytest.mark.parametrize("fraction", [0.0, 1.0, -0.1, 1.5])
def test_gmrq_validates_train_fraction_range(fraction):
    pytest.importorskip("deeptime")
    be = DeeptimeBackend()
    with pytest.raises(BackendError, match="train_fraction"):
        be.gmrq(
            [_chain_dtraj()],
            lag_frames=1,
            folds=2,
            score_dim=2,
            seed=0,
            train_fraction=fraction,
        )


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------


def _cfg(name, python=None):
    return SimpleNamespace(engine=SimpleNamespace(name=name, python=python))


def test_get_backend_auto_returns_deeptime():
    pytest.importorskip("deeptime")
    be = get_backend(_cfg("auto"))
    assert isinstance(be, DeeptimeBackend)
    assert be.name == "deeptime"


def test_get_backend_rejects_unknown_engine():
    with pytest.raises(BackendError, match="engine"):
        get_backend(_cfg("bogus"))


def test_get_backend_rejects_python_subprocess_request():
    with pytest.raises(BackendError, match="subprocess|later task"):
        get_backend(_cfg("deeptime", python="/usr/bin/python3"))


@pytest.mark.parametrize("name", ["pyemma", "msmbuilder"])
def test_get_backend_reports_later_task_for_future_engines(name):
    with pytest.raises(BackendError, match="later task"):
        get_backend(_cfg(name))


def test_get_backend_missing_deeptime_reports_install_hint(monkeypatch):
    import pdb_md.msm.backends as backends

    monkeypatch.setattr(backends, "_deeptime_available", lambda: False)
    with pytest.raises(BackendError) as excinfo:
        get_backend(_cfg("deeptime"))
    assert excinfo.value.hint is not None
    assert "pdb-md[msm]" in excinfo.value.hint

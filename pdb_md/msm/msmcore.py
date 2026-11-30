"""Backend-neutral core helpers for microstate MSM construction.

This module holds the pieces of the ``build`` stage that are not a thin wrapper
around one engine:

* :func:`trim_to_largest_connected` -- restrict a discretization to the largest
  connected set of microstates and remap the discrete trajectories onto dense
  ``0 .. n_connected - 1`` indices, splitting a trajectory wherever a frame was
  dropped.
* :func:`remap_dtrajs` -- the remapping half, exposed for callers that already
  hold a ``state_map``.

Connectivity is computed on the lag-1 transition-count graph.  deeptime is an
optional dependency and is imported lazily; a missing deeptime raises
:class:`~pdb_md.msm.errors.BackendError` with the install hint, so importing
this module never requires the optional extra.

Algorithm notes
---------------
deeptime's :func:`~deeptime.markov.compute_connected_sets` is called with
``directed=True`` (strong connectivity).  Only states that can reach each other
are kept: an absorbing sink that is entered but never left is *not* part of the
largest connected set, which is the correct notion for a reversibly estimated
MSM.  This matches the documented example where the trajectory
``[0, 1, 0, 1, 2, 2, 2]`` trims the absorbing state ``2`` away and keeps
``[0, 1]``.  (Undirected components would merge that sink into the set and
retain all three states.)
"""

from typing import List, Tuple

import numpy as np

from .errors import BackendError, PreflightError

#: Install hint shown whenever deeptime is missing.
_INSTALL_HINT = 'pip install "pdb-md[msm]"'


def _as_dtraj_list(dtrajs: object) -> List[np.ndarray]:
    """Normalize ``dtrajs`` to a list of 1-D integer arrays."""

    if isinstance(dtrajs, np.ndarray) and dtrajs.ndim == 1:
        dtrajs = [dtrajs]
    if not isinstance(dtrajs, (list, tuple)):
        raise PreflightError("dtrajs must be a list of 1-D integer arrays")
    arrays: List[np.ndarray] = []
    for index, dtraj in enumerate(dtrajs):
        array = np.asarray(dtraj)
        if array.ndim != 1:
            raise PreflightError(
                "dtrajs[{}] must be 1-D (got {} dimensions)".format(
                    index, array.ndim
                )
            )
        arrays.append(array.astype(np.intp))
    return arrays


def _check_state_range(dtrajs: List[np.ndarray], n_states: int) -> None:
    """Reject state indices outside ``0 .. n_states - 1`` (``-1`` allowed)."""

    for index, dtraj in enumerate(dtrajs):
        if dtraj.size == 0:
            continue
        highest = int(np.max(dtraj))
        if highest >= n_states:
            raise PreflightError(
                "dtrajs[{}] contains state {} but only {} states were given".format(
                    index, highest, n_states
                )
            )


def _lag1_counts(dtrajs: List[np.ndarray], n_states: int) -> np.ndarray:
    """Dense lag-1 transition-count matrix, ignoring ``-1`` frames."""

    counts = np.zeros((n_states, n_states), dtype=float)
    for dtraj in dtrajs:
        if dtraj.size < 2:
            continue
        source = dtraj[:-1]
        target = dtraj[1:]
        valid = (source >= 0) & (target >= 0)
        if np.any(valid):
            np.add.at(counts, (source[valid], target[valid]), 1.0)
    return counts


def connected_components(
    dtrajs: object, n_states: int
) -> Tuple[np.ndarray, List[np.ndarray]]:
    """Return ``(lag1_counts, components)`` for the given discretization.

    ``components`` is deeptime's list of state-index arrays (descending by
    size, ties unspecified).  ``dtrajs`` may be a list of 1-D arrays or a
    single 1-D array.
    """

    try:
        from deeptime.markov import compute_connected_sets
    except ImportError as exc:  # pragma: no cover - exercised without the extra
        raise BackendError(
            "deeptime is required for connectivity analysis but is not installed",
            hint=_INSTALL_HINT,
        ) from exc

    arrays = _as_dtraj_list(dtrajs)
    n_states = int(n_states)
    if n_states < 1:
        raise PreflightError("n_states must be >= 1 (got {})".format(n_states))
    _check_state_range(arrays, n_states)

    # Only states that actually occur are microstates of the data.  An
    # unvisited state is returned by deeptime as an isolated singleton and would
    # otherwise be a candidate "largest" component; discard those nodes.
    observed_parts = [array[array >= 0] for array in arrays if array.size]
    observed = (
        set(int(state) for state in np.unique(np.concatenate(observed_parts)))
        if observed_parts
        else set()
    )

    counts = _lag1_counts(arrays, n_states)
    components = []
    for component in compute_connected_sets(counts, directed=True):
        kept = np.asarray(
            sorted(int(state) for state in component if int(state) in observed),
            dtype=np.intp,
        )
        if kept.size:
            components.append(kept)
    return counts, components


def _largest_component(components: List[np.ndarray]) -> np.ndarray:
    """Pick the largest component; ties break to the smallest state index."""

    if not components:
        raise PreflightError(
            "cannot determine connected states: no observed microstates "
            "(every frame is -1)"
        )
    ordered = sorted(
        components, key=lambda component: (-int(component.size), int(component.min()))
    )
    return ordered[0]


def _split_at_missing(mapped: np.ndarray) -> List[np.ndarray]:
    """Split ``mapped`` at every ``-1``, dropping empty/negative pieces."""

    if mapped.size == 0:
        return []
    if not np.any(mapped < 0):
        return [mapped]
    pieces: List[np.ndarray] = []
    start = 0
    for index in np.flatnonzero(mapped < 0):
        if index > start:
            pieces.append(mapped[start:index])
        start = int(index) + 1
    if start < mapped.size:
        pieces.append(mapped[start:])
    return pieces


def remap_dtrajs(
    dtrajs: object, state_map: np.ndarray, n_states: int
) -> List[np.ndarray]:
    """Remap trajectories through ``state_map`` and split at dropped frames.

    ``state_map[new] = old``.  States absent from ``state_map`` map to ``-1``
    and are removed by splitting each trajectory at every ``-1``; only non-empty
    result arrays are returned, so no ``-1`` reaches a backend.
    """

    arrays = _as_dtraj_list(dtrajs)
    n_states = int(n_states)
    _check_state_range(arrays, n_states)

    state_map = np.asarray(state_map, dtype=np.intp)
    if state_map.ndim != 1:
        raise PreflightError("state_map must be 1-D")

    lookup = np.full(n_states, -1, dtype=np.intp)
    lookup[state_map] = np.arange(state_map.size, dtype=np.intp)

    remapped: List[np.ndarray] = []
    for dtraj in arrays:
        # Negative frames (unassigned) must stay -1 and split the trajectory.
        # Indexing ``lookup`` directly would fold -1 into ``lookup[-1]`` (the
        # last state) and silently reinterpret dropped frames.
        if lookup.size:
            safe = lookup[np.clip(dtraj, 0, lookup.size - 1)]
        else:  # pragma: no cover - n_states >= 1 is enforced upstream
            safe = np.full(dtraj.shape, -1, dtype=np.intp)
        mapped = np.where(dtraj < 0, -1, safe)
        remapped.extend(_split_at_missing(mapped))
    return remapped


def trim_to_largest_connected(
    dtrajs: object, n_states: int
) -> Tuple[List[np.ndarray], np.ndarray]:
    """Restrict ``dtrajs`` to the largest connected set and remap the states.

    Returns ``(remapped_dtrajs, state_map)`` with ``state_map[new] = old`` and
    ``state_map`` sorted ascending.  Trajectories are split at every dropped
    frame; empty pieces are omitted.
    """

    _counts, components = connected_components(dtrajs, n_states)
    largest = _largest_component(components)
    state_map = np.sort(np.asarray(largest, dtype=np.intp))
    remapped = remap_dtrajs(dtrajs, state_map, n_states)
    return remapped, state_map

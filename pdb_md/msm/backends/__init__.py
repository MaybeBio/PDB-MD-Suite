"""Pluggable MSM backends.

This package exposes the backend-neutral :class:`Backend` protocol, the
:class:`TransitionModel` result type, the deeptime implementation, and the
:func:`get_backend` factory.  Importing the package never imports a heavy engine
at module scope; deeptime is loaded inside the methods that use it.
"""

import importlib.util
from typing import Any, Dict, Optional, Tuple

from ..errors import BackendError
from .base import Backend, TransitionModel
from .deeptime_backend import DeeptimeBackend

#: Install hint shared with the deeptime backend.
_INSTALL_HINT = 'pip install "pdb-md[msm]"'

#: Engines implemented in this task.  Task 14 extends this mapping.
_BACKEND_FACTORIES: Dict[str, Any] = {
    "deeptime": DeeptimeBackend,
}

#: Engines whose adapters arrive in a later task.
_LATER_TASKS: Dict[str, str] = {
    "pyemma": "a later task",
    "msmbuilder": "a later task",
}


def _engine_fields(cfg: Any) -> Tuple[str, Optional[str]]:
    """Extract ``(name, python)`` from a run config or a duck-typed stand-in."""

    engine = getattr(cfg, "engine", None)
    name = getattr(engine, "name", None)
    python = getattr(engine, "python", None)
    return ("auto" if name in (None, "") else str(name)), python


def _deeptime_available() -> bool:
    try:
        return importlib.util.find_spec("deeptime") is not None
    except (ImportError, AttributeError, ValueError):  # pragma: no cover - odd installs
        return False


def get_backend(cfg: Any) -> Backend:
    """Return the backend selected by ``cfg.engine``.

    ``auto`` and ``deeptime`` select :class:`DeeptimeBackend`.  ``pyemma`` and
    ``msmbuilder`` are recognised but raise :class:`BackendError` until their
    adapters land in a later task.  A non-null ``engine.python`` requests the
    subprocess backend, which is also deferred to a later task.
    """

    name, python = _engine_fields(cfg)
    if python:
        raise BackendError(
            "the subprocess MSM backend (engine.python={!r}) is not available "
            "yet".format(python),
            hint="use engine.python: null; the subprocess backend arrives in a later task",
        )

    if name == "auto":
        name = "deeptime"

    if name in _LATER_TASKS:
        raise BackendError(
            "the {!r} MSM backend arrives in {}".format(name, _LATER_TASKS[name]),
            hint="use engine.name: deeptime for now",
        )

    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise BackendError(
            "unknown MSM engine {!r} (expected auto, deeptime, pyemma or "
            "msmbuilder)".format(name)
        )

    if name == "deeptime" and not _deeptime_available():
        raise BackendError(
            "deeptime is required for MSM analysis but is not installed",
            hint=_INSTALL_HINT,
        )
    return factory()


__all__ = [
    "Backend",
    "TransitionModel",
    "DeeptimeBackend",
    "get_backend",
]

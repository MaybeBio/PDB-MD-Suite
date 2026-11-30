"""Pluggable MSM backends.

This package exposes the backend-neutral :class:`Backend` protocol, the
:class:`TransitionModel` result type, the three in-process adapters
(deeptime, PyEMMA, MSMBuilder), the subprocess adapter, and the
:func:`get_backend` factory.  Importing the package never imports a heavy
engine at module scope; each adapter loads its engine inside the methods that
use it.
"""

import importlib.util
from typing import Any, Dict, Optional, Tuple

from ..errors import BackendError
from .base import Backend, TransitionModel
from .deeptime_backend import DeeptimeBackend
from .msmbuilder_backend import MSMBuilderBackend
from .pyemma_backend import PyEMMABackend
from .subprocess_backend import SubprocessBackend

#: Install hints per engine, shown when the library cannot be imported.
_INSTALL_HINTS: Dict[str, str] = {
    "deeptime": 'pip install "pdb-md[msm]"',
    "pyemma": "pip install pyemma",
    "msmbuilder": "pip install msmbuilder",
}

#: In-process engine factories.
_BACKEND_FACTORIES: Dict[str, Any] = {
    "deeptime": DeeptimeBackend,
    "pyemma": PyEMMABackend,
    "msmbuilder": MSMBuilderBackend,
}


def _engine_fields(cfg: Any) -> Tuple[str, Optional[str]]:
    """Extract ``(name, python)`` from a run config or a duck-typed stand-in."""

    engine = getattr(cfg, "engine", None)
    name = getattr(engine, "name", None)
    python = getattr(engine, "python", None)
    return ("auto" if name in (None, "") else str(name)), python


def _library_available(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, AttributeError, ValueError):  # pragma: no cover - odd installs
        return False


def _deeptime_available() -> bool:
    #: Kept as a named helper so tests can monkeypatch availability.
    return _library_available("deeptime")


def _require_engine(name: str) -> None:
    available = _deeptime_available() if name == "deeptime" else _library_available(name)
    if not available:
        raise BackendError(
            "{} is required for MSM analysis but is not installed".format(name),
            hint=_INSTALL_HINTS[name],
        )


def get_backend(cfg: Any) -> Backend:
    """Return the backend selected by ``cfg.engine``.

    ``auto`` selects deeptime.  ``deeptime``, ``pyemma`` and ``msmbuilder``
    select the matching in-process adapter; a missing library raises
    :class:`BackendError` with an install hint.  A non-null ``engine.python``
    returns a :class:`SubprocessBackend` that runs the selected engine in that
    interpreter (so the library need not be installed in this one).
    """

    name, python = _engine_fields(cfg)
    if name == "auto":
        name = "deeptime"

    if name not in _BACKEND_FACTORIES:
        raise BackendError(
            "unknown MSM engine {!r} (expected auto, deeptime, pyemma or "
            "msmbuilder)".format(name)
        )

    if python:
        return SubprocessBackend(str(python), name)

    _require_engine(name)
    return _BACKEND_FACTORIES[name]()


__all__ = [
    "Backend",
    "TransitionModel",
    "DeeptimeBackend",
    "PyEMMABackend",
    "MSMBuilderBackend",
    "SubprocessBackend",
    "get_backend",
]

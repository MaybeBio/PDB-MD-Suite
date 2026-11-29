"""Detection of the optional MSM engine dependencies.

This module backs the always-available ``pdb-md msm`` command group, so it must
not import deeptime, mdtraj, or any other heavy optional package at module
level.  Availability is probed with :func:`importlib.util.find_spec`; when a
specific interpreter is supplied the probe runs in a subprocess and the main
process never touches the target package.
"""

import importlib.util
import json
import subprocess
from dataclasses import dataclass
from typing import List, Optional

#: Engine used when the caller asks for automatic backend selection.
AUTO_ENGINE = "deeptime"

#: Packages that every MSM run needs, regardless of the selected engine.
CORE_PACKAGES = ("mdtraj",)

# Interpreter snippet: prints exactly one JSON line describing a module.
# The module name is passed as argv[1] so it never has to be interpolated
# into executable source.
_PROBE = """
import importlib.util
import json
import sys

name = sys.argv[1]
spec = importlib.util.find_spec(name)
info = {"name": name, "available": spec is not None, "version": None, "detail": ""}
if spec is None:
    info["detail"] = name + " is not installed (module not found)"
else:
    info["detail"] = name + " is available"
    try:
        import importlib.metadata as metadata
        info["version"] = metadata.version(name)
    except Exception:
        pass
print(json.dumps(info))
"""


@dataclass(frozen=True)
class EngineStatus:
    """Outcome of probing one optional engine package."""

    name: str
    available: bool
    version: Optional[str]
    detail: str


def _check_locally(name: str) -> EngineStatus:
    """Probe ``name`` in the current interpreter without importing it."""

    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, AttributeError, ValueError) as exc:
        return EngineStatus(
            name, False, None, "{} is not installed ({})".format(name, exc)
        )
    if spec is None:
        return EngineStatus(name, False, None, "{} is not installed (module not found)".format(name))

    version = None
    try:
        import importlib.metadata as metadata

        version = metadata.version(name)
    except Exception:
        # Distribution metadata may be absent (stdlib modules, vendored
        # packages); availability was already established by find_spec.
        pass
    return EngineStatus(name, True, version, "{} is available".format(name))


def _check_in_interpreter(name: str, python: str) -> EngineStatus:
    """Probe ``name`` by running a JSON-printing snippet in ``python``."""

    try:
        proc = subprocess.run(
            [python, "-c", _PROBE, name],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        return EngineStatus(
            name, False, None, "cannot run {!r}: {}".format(python, exc)
        )

    if proc.returncode != 0:
        detail = "probe with {!r} exited with code {}".format(python, proc.returncode)
        stderr = [line for line in proc.stderr.splitlines() if line.strip()]
        if stderr:
            detail += ": " + stderr[-1].strip()
        return EngineStatus(name, False, None, detail)

    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        return EngineStatus(
            name, False, None, "probe with {!r} produced no output".format(python)
        )
    try:
        payload = json.loads(lines[-1])
    except (TypeError, ValueError):
        return EngineStatus(
            name,
            False,
            None,
            "probe with {!r} produced unparsable output: {!r}".format(python, lines[-1]),
        )

    return EngineStatus(
        name=str(payload.get("name", name)),
        available=bool(payload.get("available", False)),
        version=payload.get("version"),
        detail=str(payload.get("detail", "")),
    )


def check_engine(name: str, python: Optional[str] = None) -> EngineStatus:
    """Report whether the optional package ``name`` is importable.

    The target package is never imported in the current process.  With
    ``python`` set, the probe runs in that interpreter instead; a non-zero exit
    or unparsable output is reported as unavailable with an explanatory
    ``detail``.
    """

    if python is None:
        return _check_locally(name)
    return _check_in_interpreter(name, python)


def required_missing(engine: str) -> List[str]:
    """Return the required packages that are not installed.

    ``mdtraj`` is always required.  The selected engine package is required
    too; ``engine="auto"`` treats ``deeptime`` as the selected engine.
    """

    selected = AUTO_ENGINE if engine in (None, "", "auto") else engine

    packages: List[str] = []
    for name in CORE_PACKAGES + (selected,):
        if name not in packages:
            packages.append(name)

    return [name for name in packages if not check_engine(name).available]

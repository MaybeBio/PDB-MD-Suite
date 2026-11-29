"""Exception hierarchy for the optional ``pdb-md msm`` module.

Exit codes mirror the ``pdb-md md`` pipeline and are consumed by the CLI:

* 0 - success
* 1 - backend failure (an MSM engine failed)
* 2 - configuration error (bad user input/config file)
* 3 - preflight failure (an optional dependency is missing)
"""

from typing import Optional


class MsmError(Exception):
    """Base class for all MSM errors."""

    exit_code: int = 1

    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def render(self) -> str:
        """Return the user-facing representation, including the hint."""
        if self.hint:
            return "{}\nHint: {}".format(self.message, self.hint)
        return self.message


class ConfigError(MsmError):
    """Invalid user configuration (exit code 2)."""

    exit_code = 2


class PreflightError(MsmError):
    """A required environment prerequisite is missing (exit code 3)."""

    exit_code = 3


class BackendError(MsmError):
    """An MSM backend/engine failed (exit code 1)."""

    exit_code = 1

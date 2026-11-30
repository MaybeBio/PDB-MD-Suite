"""Backend adapter that runs operations in another Python interpreter.

This lets the Python-3.14 main environment use a backend (PyEMMA/MSMBuilder)
that is only installed in a different environment.  Every protocol method
serialises its inputs to a temporary directory, invokes
``python -m pdb_md.msm.backends.worker`` with that interpreter, and decodes
the worker's ``result.json`` manifest.

The repository root is prepended to ``PYTHONPATH`` for the child process, so
the target interpreter does not need ``pdb-md`` installed.  Any non-zero exit
or missing result is reported as
:class:`~pdb_md.msm.errors.BackendError` with the tail of the worker's stderr.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..errors import BackendError
from .base import TransitionModel

#: Repository root (the directory containing the ``pdb_md`` package).
_REPO_ROOT = Path(__file__).resolve().parents[3]

_STDERR_TAIL = 4000


def _tail(text: Optional[str]) -> str:
    if not text:
        return "<no stderr>"
    return text[-_STDERR_TAIL:]


def _load_result(result_path: Path, out_dir: Path) -> Dict[str, Any]:
    manifest = json.loads(result_path.read_text())
    result: Dict[str, Any] = {}
    for key, filename in manifest.get("arrays", {}).items():
        result[key] = np.load(out_dir / filename)
    for key, value in manifest.get("scalars", {}).items():
        result[key] = value
    for key, items in manifest.get("lists", {}).items():
        result[key] = [
            np.load(out_dir / item)
            if isinstance(item, str) and item.endswith(".npy")
            else item
            for item in items
        ]
    return result


class SubprocessBackend:
    """Run a backend from another Python environment via ``worker.py``."""

    mode = "subprocess"

    def __init__(self, python: str, engine: str) -> None:
        self.python = python
        self.name = str(engine)
        self.version: Optional[str] = None

    # -- worker plumbing ---------------------------------------------------

    def _environment(self) -> Dict[str, str]:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(_REPO_ROOT) + (
            os.pathsep + existing if existing else ""
        )
        return env

    def _run(
        self, operation: str, params: Dict[str, Any], inputs: List[Any]
    ) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="pdb-md-msm-") as tmp:
            job_dir = Path(tmp)
            out_dir = job_dir / "out"
            out_dir.mkdir()

            arrays = [np.asarray(array) for array in inputs]
            for index, array in enumerate(arrays):
                np.save(job_dir / "in_{}.npy".format(index), array)

            payload = dict(params)
            payload["n_inputs"] = len(arrays)
            job = {
                "engine": self.name,
                "operation": operation,
                "params": payload,
            }
            job_path = job_dir / "job.json"
            job_path.write_text(json.dumps(job))

            command = [
                self.python,
                "-m",
                "pdb_md.msm.backends.worker",
                "--job",
                str(job_path),
                "--out",
                str(out_dir),
            ]
            try:
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    env=self._environment(),
                )
            except OSError as exc:
                raise BackendError(
                    "could not run subprocess MSM backend {!r}: {}".format(
                        self.python, exc
                    ),
                    hint="check that {} is a runnable Python interpreter".format(
                        self.python
                    ),
                ) from exc

            if proc.returncode != 0:
                raise BackendError(
                    "subprocess MSM backend {!r} (engine {!r}) failed with exit "
                    "code {}: {}".format(
                        self.python, self.name, proc.returncode, _tail(proc.stderr)
                    ),
                    hint="check that {!r} can import {!r}".format(
                        self.python, self.name
                    ),
                )

            result_path = out_dir / "result.json"
            if not result_path.is_file():
                raise BackendError(
                    "subprocess MSM backend {!r} (engine {!r}) produced no "
                    "result.json: {}".format(
                        self.python, self.name, _tail(proc.stderr)
                    )
                )
            return _load_result(result_path, out_dir)

    # -- dimensionality reduction -----------------------------------------

    def tica(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> np.ndarray:
        result = self._run(
            "tica",
            {"lag_frames": int(lag_frames), "dim": int(dim)},
            list(features),
        )
        return result["projection"]

    def tica_diagnostics(
        self, features: List[np.ndarray], lag_frames: int, dim: int
    ) -> Dict[str, Any]:
        return self._run(
            "tica_diagnostics",
            {"lag_frames": int(lag_frames), "dim": int(dim)},
            list(features),
        )

    # -- clustering --------------------------------------------------------

    def cluster(
        self,
        projection: np.ndarray,
        method: str,
        n_microstates: int,
        seed: int,
    ) -> Tuple[np.ndarray, np.ndarray]:
        result = self._run(
            "cluster",
            {
                "method": str(method),
                "n_microstates": int(n_microstates),
                "seed": int(seed),
            },
            [projection],
        )
        return result["labels"], result["centers"]

    # -- MSM ---------------------------------------------------------------

    def msm(
        self, dtrajs: List[np.ndarray], lag_frames: int, reversible: bool
    ) -> TransitionModel:
        result = self._run(
            "msm",
            {"lag_frames": int(lag_frames), "reversible": bool(reversible)},
            list(dtrajs),
        )
        return TransitionModel(
            counts=result["counts"],
            tpm=result["tpm"],
            eigenvalues=result["eigenvalues"],
            lag_frames=int(result["lag_frames"]),
        )

    # -- implied timescales ------------------------------------------------

    def its(
        self, dtrajs: List[np.ndarray], lag_frames_list: List[int], n_eigs: int
    ) -> np.ndarray:
        result = self._run(
            "its",
            {
                "lag_frames_list": [int(lag) for lag in lag_frames_list],
                "n_eigs": int(n_eigs),
            },
            list(dtrajs),
        )
        return result["its"]

    # -- Chapman-Kolmogorov ------------------------------------------------

    def ck(
        self,
        dtrajs: List[np.ndarray],
        lag_frames: int,
        ck_lags: List[int],
        n_states: int,
    ) -> Dict[str, Any]:
        return self._run(
            "ck",
            {
                "lag_frames": int(lag_frames),
                "ck_lags": [int(lag) for lag in ck_lags],
                "n_states": int(n_states),
            },
            list(dtrajs),
        )

    # -- PCCA+ -------------------------------------------------------------

    def pcca(self, tpm: np.ndarray, n_macrostates: int) -> np.ndarray:
        result = self._run(
            "pcca", {"n_macrostates": int(n_macrostates)}, [tpm]
        )
        return result["memberships"]

    # -- stationary distribution ------------------------------------------

    def stationary_distribution(self, tpm: np.ndarray) -> np.ndarray:
        result = self._run("stationary_distribution", {}, [tpm])
        return result["stationary_distribution"]

    # -- transition path theory -------------------------------------------

    def tpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> Dict[str, Any]:
        return self._run(
            "tpt",
            {"source": int(source), "sink": int(sink)},
            [coarse_tpm],
        )

    # -- mean first passage times -----------------------------------------

    def mfpt(
        self, coarse_tpm: np.ndarray, source: int, sink: int
    ) -> np.ndarray:
        result = self._run(
            "mfpt",
            {"source": int(source), "sink": int(sink)},
            [coarse_tpm],
        )
        return result["mfpt"]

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
        return self._run(
            "gmrq",
            {
                "lag_frames": int(lag_frames),
                "folds": int(folds),
                "score_dim": int(score_dim),
                "seed": int(seed),
                "train_fraction": float(train_fraction),
            },
            list(dtrajs),
        )

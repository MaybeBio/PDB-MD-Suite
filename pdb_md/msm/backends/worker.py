"""Subprocess worker: run one MSM backend operation in another interpreter.

Invoked by :class:`~pdb_md.msm.backends.subprocess_backend.SubprocessBackend`::

    python -m pdb_md.msm.backends.worker --job job.json --out outdir

``job.json`` has the shape::

    {"engine": "deeptime" | "pyemma" | "msmbuilder",
     "operation": "<name>", "params": {...}}

Input arrays are read from ``in_0.npy``, ``in_1.npy`` ... in the job
directory; ``params["n_inputs"]`` says how many there are.  Results are written
as ``out_<key>.npy`` for arrays plus a ``result.json`` manifest::

    {"arrays": {key: filename}, "scalars": {key: value},
     "lists": {key: [value-or-filename, ...]}}

Only numpy and the selected backend module are imported, so a target
interpreter needs neither ``mdtraj`` nor the ``pdb-md`` CLI to run a job.
"""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np


def _load_backend(engine: str) -> Any:
    """Instantiate the in-process backend for ``engine`` (never a subprocess)."""

    if engine in ("auto", "deeptime"):
        from .deeptime_backend import DeeptimeBackend

        return DeeptimeBackend()
    if engine == "pyemma":
        from .pyemma_backend import PyEMMABackend

        return PyEMMABackend()
    if engine == "msmbuilder":
        from .msmbuilder_backend import MSMBuilderBackend

        return MSMBuilderBackend()
    raise ValueError("unknown MSM engine {!r} in worker job".format(engine))


def _as_model_dict(model: Any) -> Dict[str, Any]:
    return {
        "counts": np.asarray(model.counts),
        "tpm": np.asarray(model.tpm),
        "eigenvalues": np.asarray(model.eigenvalues),
        "lag_frames": int(model.lag_frames),
    }


def _run_operation(
    backend: Any, operation: str, params: Dict[str, Any], inputs: List[np.ndarray]
) -> Dict[str, Any]:
    """Dispatch ``operation`` against ``backend`` and return named results."""

    if operation == "tica":
        projection = backend.tica(
            inputs, int(params["lag_frames"]), int(params["dim"])
        )
        return {"projection": np.asarray(projection)}

    if operation == "tica_diagnostics":
        diagnostics = backend.tica_diagnostics(
            inputs, int(params["lag_frames"]), int(params["dim"])
        )
        return {key: np.asarray(value) for key, value in diagnostics.items()}

    if operation == "cluster":
        labels, centers = backend.cluster(
            inputs[0],
            str(params["method"]),
            int(params["n_microstates"]),
            int(params["seed"]),
        )
        return {"labels": np.asarray(labels), "centers": np.asarray(centers)}

    if operation == "msm":
        model = backend.msm(
            inputs, int(params["lag_frames"]), bool(params["reversible"])
        )
        return _as_model_dict(model)

    if operation == "its":
        values = backend.its(
            inputs,
            [int(lag) for lag in params["lag_frames_list"]],
            int(params["n_eigs"]),
        )
        return {"its": np.asarray(values)}

    if operation == "ck":
        return dict(
            backend.ck(
                inputs,
                int(params["lag_frames"]),
                [int(lag) for lag in params["ck_lags"]],
                int(params["n_states"]),
            )
        )

    if operation == "pcca":
        memberships = backend.pcca(inputs[0], int(params["n_macrostates"]))
        return {"memberships": np.asarray(memberships)}

    if operation == "stationary_distribution":
        pi = backend.stationary_distribution(inputs[0])
        return {"stationary_distribution": np.asarray(pi)}

    if operation == "tpt":
        return dict(
            backend.tpt(
                inputs[0], int(params["source"]), int(params["sink"])
            )
        )

    if operation == "mfpt":
        matrix = backend.mfpt(inputs[0], int(params["source"]), int(params["sink"]))
        return {"mfpt": np.asarray(matrix)}

    if operation == "gmrq":
        return dict(
            backend.gmrq(
                inputs,
                int(params["lag_frames"]),
                int(params["folds"]),
                int(params["score_dim"]),
                int(params["seed"]),
                train_fraction=float(params.get("train_fraction", 0.5)),
            )
        )

    raise ValueError("unknown MSM operation {!r}".format(operation))


def _scalar(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    return value


def _is_scalar(value: Any) -> bool:
    return isinstance(
        value, (str, bool, int, float, np.integer, np.floating, np.bool_)
    )


def _encode_result(result: Dict[str, Any], out_dir: Path) -> None:
    """Write arrays/scalars/lists and a ``result.json`` manifest."""

    arrays: Dict[str, str] = {}
    scalars: Dict[str, Any] = {}
    lists: Dict[str, List[Any]] = {}

    for key, value in result.items():
        if isinstance(value, np.ndarray):
            filename = "out_{}.npy".format(key)
            np.save(out_dir / filename, value)
            arrays[key] = filename
        elif _is_scalar(value):
            scalars[key] = _scalar(value)
        elif isinstance(value, (list, tuple)):
            encoded: List[Any] = []
            for index, item in enumerate(value):
                if isinstance(item, np.ndarray):
                    filename = "out_{}_{}.npy".format(key, index)
                    np.save(out_dir / filename, item)
                    encoded.append(filename)
                elif _is_scalar(item):
                    encoded.append(_scalar(item))
                else:
                    raise TypeError(
                        "cannot encode {!r} in result list {!r}".format(
                            type(item), key
                        )
                    )
            lists[key] = encoded
        else:
            raise TypeError(
                "cannot encode {!r} for result key {!r}".format(type(value), key)
            )

    manifest = {"arrays": arrays, "scalars": scalars, "lists": lists}
    (out_dir / "result.json").write_text(json.dumps(manifest))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pdb_md.msm.backends.worker",
        description="Run one MSM backend operation for the subprocess adapter.",
    )
    parser.add_argument("--job", required=True, help="path to job.json")
    parser.add_argument("--out", required=True, help="directory for the results")
    args = parser.parse_args(argv)

    job_path = Path(args.job)
    job_dir = job_path.parent
    out_dir = Path(args.out)
    job = json.loads(job_path.read_text())

    params = dict(job.get("params") or {})
    n_inputs = int(params.pop("n_inputs", 1))
    inputs = [
        np.load(job_dir / "in_{}.npy".format(index)) for index in range(n_inputs)
    ]

    backend = _load_backend(str(job["engine"]))
    result = _run_operation(backend, str(job["operation"]), params, inputs)

    out_dir.mkdir(parents=True, exist_ok=True)
    _encode_result(result, out_dir)
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())

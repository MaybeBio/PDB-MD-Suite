"""``tpt`` stage: transition-path theory on the macrostate TPM.

The stage consumes the PCCA+ coarse model written by ``macro`` and computes
transition-path theory between the macrostate ``source`` and ``sink`` given in
``tpt.source`` / ``tpt.sink``:

* ``tpt/fluxes.csv`` -- one row per nonzero net reactive-flux transition
  (``from != to`` and ``flux > 1e-12``), sorted by flux descending.
* ``tpt/pathways.json`` -- the dominant reaction pathways, each as
  ``{"states": [int, ...], "probability": float, "flux": float}`` where
  ``probability = path_flux / sum(path_fluxes)`` (all zero when the summed
  path flux is zero), plus ``total_flux``.
* ``tpt/mfpt.npy`` -- the full mean-first-passage-time matrix in units of the
  macrostate lag (diagonal zero).
* ``tpt/meta.json`` -- ``source``, ``sink``, ``n_macrostates``, ``total_flux``,
  ``n_pathways``, ``method: "tpt"`` and the backend name/version.

All heavy lifting happens in the backend: :meth:`Backend.tpt` returns the net
flux, total flux, pathways, and path fluxes, and :meth:`Backend.mfpt` returns
the matrix.  The stage only validates and serialises; source/sink are checked
here as well so a programmatically constructed (unvalidated) config still
fails with :class:`~pdb_md.msm.errors.ConfigError` rather than a backend error.
"""

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from ..config import MsmRunConfig
from ..errors import ConfigError, PreflightError
from ..state import file_fingerprint, hash_or_missing, sha256_parts

#: Artifact file names (relative to ``<root>/tpt``).
_ARTIFACTS = ("fluxes.csv", "pathways.json", "mfpt.npy", "meta.json")

#: Net-flux transitions at or below this magnitude are not written.
_FLUX_TOL = 1e-12

#: Diagonal tolerance when verifying the MFPT matrix.
_DIAGONAL_TOL = 1e-9

#: Tolerance for the pathway-probability sum.
_PROBABILITY_TOL = 1e-6


def _validated_source_sink(
    source: int, sink: int, n_macrostates: int
) -> None:
    """Raise :class:`ConfigError` unless source/sink are valid macro indices."""

    for label, state in (("source", source), ("sink", sink)):
        if not 0 <= int(state) < int(n_macrostates):
            raise ConfigError(
                "tpt.{} must satisfy 0 <= {} < n_macrostates ({}) (got {})".format(
                    label, label, int(n_macrostates), int(state)
                )
            )
    if int(source) == int(sink):
        raise ConfigError(
            "tpt.source and tpt.sink must differ (both {})".format(int(source))
        )


class TptStage:
    """Compute macrostate reactive fluxes, pathways, and MFPTs."""

    key = "tpt"
    deps = ("macro",)

    def __init__(self, cfg: Optional[MsmRunConfig] = None) -> None:
        self._cfg = cfg

    def artifacts(self, cfg: MsmRunConfig, root: Path) -> List[Path]:
        tpt_root = Path(root) / "tpt"
        return [tpt_root / name for name in _ARTIFACTS]

    def input_hash(self, cfg: MsmRunConfig, root: Path) -> str:
        macro_root = Path(root) / "macro"
        tpt_config = None if cfg.tpt is None else asdict(cfg.tpt)
        parts = [sha256_parts([tpt_config])]
        for name in ("coarse_tpm.npy", "stationary.npy", "meta.json"):
            parts.append(
                hash_or_missing(macro_root / name, root, hash_fn=file_fingerprint)
            )
        return sha256_parts(parts)

    def run(self, ctx) -> None:
        cfg = ctx.cfg
        root = Path(ctx.root)
        backend = ctx.backend

        if cfg.tpt is None:
            raise ConfigError(
                "the tpt stage requires a 'tpt' configuration section"
            )
        source = int(cfg.tpt.source)
        sink = int(cfg.tpt.sink)
        # Validate against the configured macrostate count before touching any
        # artifact, so an unvalidated config fails fast with a ConfigError.
        configured_n = cfg.macro.n_macrostates
        if configured_n is not None:
            _validated_source_sink(source, sink, int(configured_n))

        macro_root = root / "macro"
        coarse_tpm = np.asarray(
            np.load(macro_root / "coarse_tpm.npy"), dtype=float
        )
        if coarse_tpm.ndim != 2 or coarse_tpm.shape[0] != coarse_tpm.shape[1]:
            raise PreflightError(
                "macro coarse_tpm is not square (shape {})".format(
                    coarse_tpm.shape
                )
            )
        n_macrostates = int(coarse_tpm.shape[0])

        # Loaded per the stage contract; its shape is a cheap consistency check
        # on the macro model this stage builds on.
        stationary = np.asarray(
            np.load(macro_root / "stationary.npy"), dtype=float
        )
        if stationary.shape != (n_macrostates,):
            raise PreflightError(
                "macro stationary has shape {} but expected ({},)".format(
                    stationary.shape, n_macrostates
                )
            )

        try:
            macro_meta = json.loads((macro_root / "meta.json").read_text())
        except (OSError, ValueError) as exc:
            raise PreflightError(
                "macro meta.json is not valid JSON: {}".format(exc)
            ) from exc
        if int(macro_meta.get("n_macrostates", -1)) != n_macrostates:
            raise PreflightError(
                "macro meta.json n_macrostates does not match coarse_tpm shape"
            )

        _validated_source_sink(source, sink, n_macrostates)

        result = backend.tpt(coarse_tpm, source, sink)
        mfpt = np.asarray(backend.mfpt(coarse_tpm, source, sink), dtype=float)
        if mfpt.shape != (n_macrostates, n_macrostates):
            raise PreflightError(
                "backend mfpt has shape {} but expected ({}, {})".format(
                    mfpt.shape, n_macrostates, n_macrostates
                )
            )

        net_flux = np.asarray(result["net_flux"], dtype=float)
        if net_flux.shape != (n_macrostates, n_macrostates):
            raise PreflightError(
                "backend net_flux has shape {} but expected ({}, {})".format(
                    net_flux.shape, n_macrostates, n_macrostates
                )
            )
        total_flux = float(result["total_flux"])

        raw_paths = result.get("paths", []) or []
        raw_fluxes = result.get("path_fluxes", []) or []
        if len(raw_paths) != len(raw_fluxes):
            raise PreflightError(
                "backend returned {} pathways but {} path fluxes".format(
                    len(raw_paths), len(raw_fluxes)
                )
            )
        path_fluxes = [float(value) for value in raw_fluxes]
        path_flux_sum = float(np.sum(path_fluxes)) if path_fluxes else 0.0
        pathways: List[Dict[str, Any]] = []
        for path, path_flux in zip(raw_paths, path_fluxes):
            probability = (
                float(path_flux / path_flux_sum) if path_flux_sum != 0.0 else 0.0
            )
            pathways.append(
                {
                    "states": [int(state) for state in np.asarray(path)],
                    "probability": probability,
                    "flux": float(path_flux),
                }
            )

        tpt_root = root / "tpt"
        tpt_root.mkdir(parents=True, exist_ok=True)
        self._write_fluxes(tpt_root / "fluxes.csv", net_flux, n_macrostates)
        (tpt_root / "pathways.json").write_text(
            json.dumps(
                {"paths": pathways, "total_flux": total_flux}, indent=2
            )
            + "\n"
        )
        np.save(tpt_root / "mfpt.npy", mfpt)

        meta = {
            "source": source,
            "sink": sink,
            "n_macrostates": n_macrostates,
            "total_flux": total_flux,
            "n_pathways": len(pathways),
            "method": "tpt",
            "backend": getattr(backend, "name", None),
            "backend_version": getattr(backend, "version", None),
        }
        (tpt_root / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    @staticmethod
    def _write_fluxes(
        path: Path, net_flux: np.ndarray, n_macrostates: int
    ) -> None:
        """Write one row per nonzero off-diagonal net flux, descending."""

        rows = []
        for origin in range(n_macrostates):
            for target in range(n_macrostates):
                if origin == target:
                    continue
                value = float(net_flux[origin, target])
                if value > _FLUX_TOL:
                    rows.append((origin, target, value))
        rows.sort(key=lambda row: row[2], reverse=True)
        with open(path, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["from", "to", "flux"])
            for origin, target, value in rows:
                writer.writerow([origin, target, value])

    def verify(self, cfg: MsmRunConfig, root: Path) -> None:
        if cfg.tpt is None:
            raise ConfigError(
                "the tpt stage requires a 'tpt' configuration section"
            )
        source = int(cfg.tpt.source)
        sink = int(cfg.tpt.sink)

        tpt_root = Path(root) / "tpt"
        for name in _ARTIFACTS:
            if not (tpt_root / name).is_file():
                raise PreflightError(
                    "tpt artifact missing: {}".format(tpt_root / name)
                )


        try:
            meta = json.loads((tpt_root / "meta.json").read_text())
        except (OSError, ValueError) as exc:
            raise PreflightError(
                "tpt meta.json is not valid JSON: {}".format(exc)
            ) from exc
        if int(meta.get("source", -1)) != source:
            raise PreflightError(
                "tpt meta.json source does not match the configuration"
            )
        if int(meta.get("sink", -1)) != sink:
            raise PreflightError(
                "tpt meta.json sink does not match the configuration"
            )

        mfpt = np.load(tpt_root / "mfpt.npy")
        if mfpt.ndim != 2 or mfpt.shape[0] != mfpt.shape[1]:
            raise PreflightError(
                "tpt mfpt.npy is not square (shape {})".format(mfpt.shape)
            )
        n_macrostates = int(mfpt.shape[0])
        if int(meta.get("n_macrostates", -1)) != n_macrostates:
            raise PreflightError(
                "tpt meta.json n_macrostates does not match mfpt.npy"
            )
        if not np.allclose(np.diag(mfpt), 0.0, atol=_DIAGONAL_TOL):
            raise PreflightError("tpt mfpt.npy diagonal is not zero")

        try:
            payload = json.loads((tpt_root / "pathways.json").read_text())
        except (OSError, ValueError) as exc:
            raise PreflightError(
                "tpt pathways.json is not valid JSON: {}".format(exc)
            ) from exc
        pathways = payload.get("paths", [])
        if not isinstance(pathways, list):
            raise PreflightError("tpt pathways.json 'paths' must be a list")

        probabilities: List[float] = []
        path_flux_sum = 0.0
        for entry in pathways:
            try:
                states = [int(state) for state in entry["states"]]
                probability = float(entry["probability"])
                path_flux = float(entry.get("flux", 0.0))
            except (KeyError, TypeError, ValueError) as exc:
                raise PreflightError(
                    "tpt pathways.json has an invalid pathway: {}".format(exc)
                ) from exc
            if not states:
                raise PreflightError("tpt pathways.json has an empty pathway")
            if states[0] != source or states[-1] != sink:
                raise PreflightError(
                    "tpt pathway {} does not run from source {} to sink {}".format(
                        states, source, sink
                    )
                )
            if not 0.0 <= probability <= 1.0:
                raise PreflightError(
                    "tpt pathway probability {} is outside [0, 1]".format(
                        probability
                    )
                )
            probabilities.append(probability)
            path_flux_sum += path_flux

        if path_flux_sum > 0.0 and probabilities:
            if not np.isclose(
                float(np.sum(probabilities)), 1.0, atol=_PROBABILITY_TOL
            ):
                raise PreflightError(
                    "tpt pathway probabilities do not sum to 1"
                )

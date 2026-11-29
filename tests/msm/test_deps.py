"""Tests for :mod:`pdb_md.msm.deps` (optional MSM dependency probing)."""

import dataclasses
import sys

import pytest

from pdb_md.msm import deps
from pdb_md.msm.deps import EngineStatus, check_engine, required_missing


def test_check_engine_reports_missing_without_import_error():
    status = check_engine("definitely-not-a-package")
    assert status.available is False
    assert status.name == "definitely-not-a-package"
    assert "not installed" in status.detail.lower()


def test_check_engine_reports_stdlib_module_as_available():
    status = check_engine("json")
    assert status.available is True
    assert status.name == "json"
    # Standard-library modules carry no distribution metadata, but the probe
    # must still succeed and say so.
    assert status.detail


def test_engine_status_is_a_frozen_dataclass():
    status = EngineStatus(name="json", available=True, version=None, detail="ok")
    assert dataclasses.is_dataclass(status)
    fields = {f.name for f in dataclasses.fields(status)}
    assert fields == {"name", "available", "version", "detail"}
    with pytest.raises(dataclasses.FrozenInstanceError):
        status.name = "changed"  # type: ignore[misc]


def test_check_engine_with_interpreter_reports_available():
    status = check_engine("json", python=sys.executable)
    assert status.available is True
    assert status.name == "json"


def test_check_engine_with_missing_interpreter_is_unavailable():
    status = check_engine("json", python="/definitely/not/an/interpreter")
    assert status.available is False
    assert status.name == "json"
    assert status.detail


def _fake_statuses(available):
    def fake_check(name, python=None):
        ok = name in available
        detail = "{} is available".format(name) if ok else "{} is not installed".format(name)
        return EngineStatus(name=name, available=ok, version=None, detail=detail)

    return fake_check


def test_required_missing_includes_mdtraj_and_auto_engine(monkeypatch):
    monkeypatch.setattr(deps, "check_engine", _fake_statuses(set()))
    assert required_missing("auto") == ["mdtraj", "deeptime"]


def test_required_missing_omits_available_packages(monkeypatch):
    monkeypatch.setattr(deps, "check_engine", _fake_statuses({"mdtraj"}))
    assert required_missing("auto") == ["deeptime"]


def test_required_missing_uses_selected_engine(monkeypatch):
    monkeypatch.setattr(deps, "check_engine", _fake_statuses({"mdtraj", "pyemma"}))
    assert required_missing("pyemma") == []
    monkeypatch.setattr(deps, "check_engine", _fake_statuses(set()))
    assert required_missing("pyemma") == ["mdtraj", "pyemma"]

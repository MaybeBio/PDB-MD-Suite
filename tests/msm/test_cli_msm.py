"""Tests for the optional ``pdb-md msm`` command group."""

import json
import shutil
import subprocess
import sys

import pytest
import typer

from pdb_md.msm import cli as msm_cli
from pdb_md.msm.config import load_config
from pdb_md.msm.deps import EngineStatus
from pdb_md.msm.errors import ConfigError, PreflightError
from pdb_md.msm.plan import engine_digest
from pdb_md.msm.state import MsmState, sha256_text

ENGINES = ("deeptime", "mdtraj", "matplotlib", "pyemma", "msmbuilder")


def _run(*args):
    return subprocess.run(
        [sys.executable, "-m", "pdb_md.cli", *args],
        capture_output=True,
        text=True,
    )


def test_msm_help_works_without_optional_deps():
    r = _run("msm", "--help")
    assert r.returncode == 0
    assert "doctor" in r.stdout


def test_top_level_help_lists_msm_group():
    r = _run("--help")
    assert r.returncode == 0
    assert "msm" in r.stdout


def test_doctor_lists_every_engine():
    r = _run("msm", "doctor")
    # Return code depends on whether the required engines are installed in the
    # interpreter running the test; only 0 (all present) or 1 (a required
    # engine is missing) are valid.
    assert r.returncode in (0, 1)
    for engine in ENGINES:
        assert engine in r.stdout


def _minimal_config(tmp_path):
    from pdb_md.msm.config import write_template

    path = tmp_path / "msm.yaml"
    write_template(path)
    return path


def test_run_dry_run_prints_plan_and_writes_nothing(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run("msm", "run", str(config), "--dry-run")
    assert r.returncode == 0, r.stderr
    for stage in (
        "featurize",
        "tica",
        "cluster",
        "build",
        "validate",
        "macro",
        "tpt",
        "report",
    ):
        assert stage in r.stdout
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "logs").exists()


def test_run_without_registered_stages_errors(tmp_path, monkeypatch):
    config = _minimal_config(tmp_path)
    monkeypatch.setattr(msm_cli, "stage_factories", lambda: {})
    with pytest.raises(ConfigError, match="no stages registered"):
        msm_cli._run_pipeline(config, False, False, None, None, None, False)


def test_status_without_state_says_no_run_state(tmp_path):
    r = _run("msm", "status", str(tmp_path))
    assert r.returncode == 0
    assert "no run state" in r.stdout


class _ChainStage:
    """Dummy stage for in-process planning tests."""

    def __init__(self, key, deps, input_seed, artifact):
        self.key = key
        self.deps = deps
        self.input_seed = input_seed
        self.artifact = artifact
        self.ran = False

    def input_hash(self, cfg, root):
        return sha256_text(self.input_seed)

    def artifacts(self, cfg, root):
        return [root / self.artifact]

    def run(self, ctx):
        self.ran = True
        (ctx.root / self.artifact).write_bytes(b"new")

    def verify(self, cfg, root):
        pass


def test_dry_run_propagates_upstream_rerun(tmp_path, monkeypatch, capsys):
    config = _minimal_config(tmp_path)
    cfg = load_config(config)
    a = _ChainStage("featurize", (), "a-v1", "a.npy")
    b = _ChainStage("tica", ("featurize",), "b", "b.npy")
    (cfg.root / "a.npy").write_bytes(b"old")
    (cfg.root / "b.npy").write_bytes(b"old")

    state = MsmState.load(cfg.root / "state.json", cfg.run_name)
    state.mark_done("featurize", sha256_text("a-v0"), [cfg.root / "a.npy"])
    state.mark_done(
        "tica",
        sha256_text(b.input_hash(cfg, cfg.root) + engine_digest(cfg)),
        [cfg.root / "b.npy"],
    )
    state.save()
    before = (cfg.root / "state.json").read_text()

    monkeypatch.setattr(
        msm_cli,
        "stage_factories",
        lambda: {"featurize": lambda cfg: a, "tica": lambda cfg: b},
    )
    code = msm_cli._run_pipeline(config, True, False, None, None, None, False)
    out = capsys.readouterr().out
    lines = {
        line.split(":")[0]: line
        for line in out.splitlines()
        if ":" in line
    }

    assert code == 0
    assert lines["featurize"].startswith("featurize: run")
    assert lines["tica"].startswith("tica: run")
    assert "upstream rerun" in lines["tica"]
    # Nothing ran and the existing state file was not touched.
    assert not a.ran and not b.ran
    assert (cfg.root / "state.json").read_text() == before
    assert not (cfg.root / "logs").exists()


def test_only_selects_one_stage_and_implies_force(tmp_path, monkeypatch, capsys):
    config = _minimal_config(tmp_path)
    cfg = load_config(config)
    macro = _ChainStage("macro", (), "macro-input", "macro.npy")
    (cfg.root / "macro.npy").write_bytes(b"old")

    state = MsmState.load(cfg.root / "state.json", cfg.run_name)
    state.mark_done("macro", macro.input_hash(cfg, cfg.root), [cfg.root / "macro.npy"])
    state.save()

    monkeypatch.setattr(
        msm_cli, "stage_factories", lambda: {"macro": lambda cfg: macro}
    )
    code = msm_cli._run_pipeline(config, True, False, None, None, "macro", False)
    lines = capsys.readouterr().out.strip().splitlines()

    assert code == 0
    assert len(lines) == 1
    assert lines[0].startswith("macro: run")
    assert "forced" in lines[0]
    assert not macro.ran


def test_from_to_range_is_inclusive(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run("msm", "run", str(config), "--dry-run", "--from", "tica", "--to", "build")
    assert r.returncode == 0, r.stderr
    keys = [line.split(":")[0] for line in r.stdout.splitlines() if line.strip()]
    assert keys == ["tica", "cluster", "build"]


def test_unknown_stage_key_errors(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run("msm", "run", str(config), "--dry-run", "--only", "nope")
    assert r.returncode == 2
    assert "unknown stage 'nope'" in r.stderr


def test_inverted_range_runs_nothing(tmp_path):
    config = _minimal_config(tmp_path)
    r = _run(
        "msm", "run", str(config), "--dry-run", "--from", "report", "--to", "featurize"
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == ""
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "logs").exists()


def test_status_on_populated_state_prints_table(tmp_path):
    cfg = load_config(_minimal_config(tmp_path))
    artifact = cfg.root / "x.npy"
    artifact.write_bytes(b"x")
    state = MsmState.load(cfg.root / "state.json", cfg.run_name)
    state.mark_done("featurize", "h", [artifact])
    state.mark_failed("tica", "boom")
    state.save()

    r = _run("msm", "status", str(tmp_path))
    assert r.returncode == 0
    assert "stage" in r.stdout and "status" in r.stdout and "last error" in r.stdout
    assert "featurize" in r.stdout and "done" in r.stdout
    assert "tica" in r.stdout and "failed" in r.stdout and "boom" in r.stdout


def test_stage_runs_exactly_one_stage(tmp_path, monkeypatch):
    config = _minimal_config(tmp_path)
    a = _ChainStage("featurize", (), "a", "a.npy")
    b = _ChainStage("tica", ("featurize",), "b", "b.npy")
    monkeypatch.setattr(
        msm_cli,
        "stage_factories",
        lambda: {"featurize": lambda cfg: a, "tica": lambda cfg: b},
    )
    monkeypatch.setattr(msm_cli, "_build_backend", lambda cfg: None)

    msm_cli.stage_cmd("featurize", config)
    assert a.ran and not b.ran
    assert (tmp_path / "state.json").exists()


def test_stage_without_registered_stages_errors(tmp_path, monkeypatch):
    config = _minimal_config(tmp_path)
    monkeypatch.setattr(msm_cli, "stage_factories", lambda: {})
    with pytest.raises(typer.Exit) as excinfo:
        msm_cli.stage_cmd("featurize", config)
    assert excinfo.value.exit_code == 2


def test_real_run_only_prints_pbc_warning(toy_traj, monkeypatch, capsys):
    pytest.importorskip("mdtraj")
    pytest.importorskip("yaml")
    prod = toy_traj.root / "06_prod" / "rep1"
    prod.mkdir(parents=True)
    shutil.copy(toy_traj.paths[0], prod / "traj.xtc")

    config = toy_traj.root / "prod.yaml"
    config.write_text(
        "schema_version: 1\n"
        "run_name: prod_run\n"
        "workdir: .\n"
        "input:\n"
        "  topology: top.pdb\n"
        '  trajectories: ["06_prod/rep1/*.xtc"]\n'
        "  pbc_state: corrected\n"
        "features:\n"
        "  - name: d\n"
        "    kind: distances\n"
        "    mode: explicit\n"
        "    pairs: [[0, 1], [1, 2]]\n"
    )
    monkeypatch.setattr(msm_cli, "_build_backend", lambda cfg: None)

    code = msm_cli._run_pipeline(
        config, False, False, None, None, "featurize", False
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "PBC" in out and "06_prod" in out
    assert (toy_traj.root / "features/manifest.json").is_file()


def test_run_records_seed_in_state(tmp_path, monkeypatch):
    config = _minimal_config(tmp_path)
    config.write_text(config.read_text().replace("seed: 0", "seed: 42", 1))
    stage = _ChainStage("featurize", (), "f", "f.npy")
    monkeypatch.setattr(
        msm_cli,
        "stage_factories",
        lambda: {"featurize": lambda cfg: stage},
    )
    monkeypatch.setattr(msm_cli, "_build_backend", lambda cfg: None)

    assert (
        msm_cli._run_pipeline(
            config, False, False, None, None, "featurize", False
        )
        == 0
    )
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["seed"] == 42


def test_stage_cluster_without_upstream_is_preflight_error(
    tmp_path, monkeypatch, capsys
):
    config = _minimal_config(tmp_path)
    monkeypatch.setattr(msm_cli, "_build_backend", lambda cfg: None)

    with pytest.raises(typer.Exit) as excinfo:
        msm_cli.stage_cmd("cluster", config)

    # PreflightError's documented exit code (3, matching ``pdb-md md``); the
    # point is a clean upstream error rather than a FileNotFoundError.
    assert excinfo.value.exit_code == PreflightError.exit_code
    err = capsys.readouterr().err
    assert "requires upstream" in err
    assert "tica" in err
    assert "FileNotFoundError" not in err


def test_report_command_is_registered():
    r = _run("msm", "report", "--help")
    assert r.returncode == 0, r.stderr
    assert "report" in r.stdout.lower()

    listing = _run("msm", "--help")
    assert listing.returncode == 0, listing.stderr
    assert "report" in listing.stdout


def test_doctor_engine_table_uses_engine_python(tmp_path, monkeypatch):
    config = _minimal_config(tmp_path)
    config.write_text(
        config.read_text().replace("python: null", 'python: "/opt/paper/python"')
    )
    calls = []

    def fake_check_engine(name, python=None):
        calls.append((name, python))
        return EngineStatus(name, True, "test", "ok")

    monkeypatch.setattr(msm_cli, "check_engine", fake_check_engine)
    monkeypatch.setattr(msm_cli, "_doctor_config", lambda config: 0)

    msm_cli.doctor_cmd(config)

    assert [name for name, _python in calls] == list(ENGINES)
    assert all(python == "/opt/paper/python" for _name, python in calls)


def _run_without_optional_deps(*args):
    """Run the CLI with the optional MSM/plot/YAML packages import-blocked."""

    repo_root = str(__import__("pathlib").Path(__file__).resolve().parents[2])
    script = (
        "import sys\n"
        "sys.path.insert(0, {root!r})\n"
        "class _Blocker:\n"
        "    blocked = {{'deeptime', 'mdtraj', 'matplotlib', 'yaml',"
        " 'pandas'}}\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.partition('.')[0] in self.blocked:\n"
        "            raise ImportError('blocked optional dependency: ' + name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Blocker())\n"
        "sys.argv = ['pdb-md'] + sys.argv[1:]\n"
        "import runpy\n"
        "runpy.run_module('pdb_md.cli', run_name='__main__')\n"
    ).format(root=repo_root)
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "args", [("--help",), ("msm", "--help"), ("fes", "--help")]
)
def test_help_works_without_optional_dependencies(args):
    r = _run_without_optional_deps(*args)

    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr

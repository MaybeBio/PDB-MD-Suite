"""Tests for the ``msm.yaml`` config model, validation, and template."""

import yaml

import pytest

from pdb_md.msm.config import load_config, write_template
from pdb_md.msm.errors import ConfigError


def write_minimal_yaml(
    tmp_path,
    *,
    topology="02_topology/conf.gro",
    trajectories=("07_pbc/rep1/traj.xtc",),
    stride=1,
    tpt=None,
    macro=None,
    omit_macro=False,
    extra_top=None,
    **section_overrides,
):
    """Write a valid minimal ``msm.yaml`` and return its path.

    ``extra_top`` is written as a literal unknown top-level key (named
    ``extra_top``) so unknown-key collection can be exercised.  Any other
    keyword is merged into the matching YAML section, or added as a new
    top-level section when the section is not already a mapping.
    """

    data = {
        "schema_version": 1,
        "run_name": "test_run",
        "workdir": ".",
        "seed": 0,
        "system": {"temperature_K": 310.0},
        "engine": {"name": "deeptime", "python": None},
        "input": {
            "topology": topology,
            "trajectories": list(trajectories),
            "pbc_state": "corrected",
            "stride": stride,
            "time_unit": "auto",
            "dt_ps": None,
            "start_ns": None,
            "end_ns": None,
        },
        "features": [
            {
                "name": "dna_protein",
                "kind": "distances",
                "selections": [
                    {"name": "base", "selection": "resname DA DC DG DT and name C1'"},
                    {"name": "protein_ca", "selection": "protein and name CA"},
                ],
                "pairs": [["base", "protein_ca"]],
                "mode": "all",
                "max_pairs": 50000,
            }
        ],
        "decomposition": {"method": "tica", "dim": 4, "lag_ns": 20.0},
        "cluster": {"method": "kcenters", "n_microstates": 500},
        "msm": {"lag_ns": 20.0, "reversible": True, "connectivity": "largest"},
        "validate": {
            "lag_grid_ns": [10, 20, 30, 40],
            "dim_grid": [2, 3, 4, 5],
            "microstate_grid": [100, 200, 300, 400, 500, 600, 700, 800],
            "gmrq_folds": 50,
            "gmrq_train_fraction": 0.5,
            "gmrq_score_dim": 3,
            "ck_lags": [1, 2, 3, 4],
            "bootstrap": 100,
        },
        "macro": {"method": "pcca+", "n_macrostates": 7},
        "report": {"formats": ["md"], "figures": ["its"]},
    }

    if macro is not None:
        data["macro"].update(macro)
    if omit_macro:
        data.pop("macro", None)
    if tpt is not None:
        data["tpt"] = dict(tpt)
    if extra_top is not None:
        data["extra_top"] = extra_top
    for name, value in section_overrides.items():
        if isinstance(value, dict) and isinstance(data.get(name), dict):
            data[name].update(value)
        else:
            data[name] = value

    path = tmp_path / "msm.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def test_tpr_topology_is_rejected(tmp_path):
    cfg = write_minimal_yaml(tmp_path, topology="system.tpr")
    with pytest.raises(ConfigError, match=r"\.tpr.*02_topology/conf\.gro"):
        load_config(cfg)


def test_tpt_requires_explicit_macrostate_count(tmp_path):
    cfg = write_minimal_yaml(
        tmp_path,
        tpt={"source": 0, "sink": 6},
        macro={"n_macrostates": None},
    )
    with pytest.raises(ConfigError, match="n_macrostates"):
        load_config(cfg)


def test_tpt_defaults_macrostate_count_when_macro_section_omitted(tmp_path):
    cfg = write_minimal_yaml(
        tmp_path,
        tpt={"source": 0, "sink": 6},
        omit_macro=True,
    )
    loaded = load_config(cfg)
    assert loaded.macro.n_macrostates == 7


def test_unknown_key_is_collected_with_others(tmp_path):
    cfg = write_minimal_yaml(tmp_path, extra_top="oops", stride=0)
    with pytest.raises(ConfigError) as exc:
        load_config(cfg)
    assert "extra_top" in str(exc.value) and "stride" in str(exc.value)


def test_template_round_trips(tmp_path):
    p = tmp_path / "msm.yaml"
    write_template(p)
    cfg = load_config(p)
    assert cfg.schema_version == 1 and len(cfg.features) >= 1


def test_minimal_config_loads_with_defaults(tmp_path):
    cfg = load_config(write_minimal_yaml(tmp_path))
    assert cfg.engine.name == "deeptime"
    assert cfg.system.temperature_K == 310.0
    assert cfg.input.stride == 1
    assert cfg.cluster.n_microstates == 500
    assert cfg.macro.n_macrostates == 7
    assert cfg.tpt is None


def test_relative_topology_resolves_against_config_dir(tmp_path):
    cfg = load_config(write_minimal_yaml(tmp_path))
    assert cfg.root == tmp_path.resolve()
    assert cfg.input.topology == cfg.root / "02_topology/conf.gro"


def test_nested_unknown_key_is_collected(tmp_path):
    cfg = write_minimal_yaml(tmp_path, input={"bogus": 1})
    with pytest.raises(ConfigError, match="bogus"):
        load_config(cfg)


def test_engine_name_is_validated(tmp_path):
    cfg = write_minimal_yaml(tmp_path, engine={"name": "nope"})
    with pytest.raises(ConfigError, match="engine.name"):
        load_config(cfg)


def test_write_template_refuses_overwrite_without_force(tmp_path):
    p = tmp_path / "msm.yaml"
    write_template(p)
    with pytest.raises(ConfigError, match="overwrite"):
        write_template(p)
    write_template(p, force=True)


def test_tpt_indices_are_bounds_checked(tmp_path):
    cfg = write_minimal_yaml(tmp_path, tpt={"source": 0, "sink": 9})
    with pytest.raises(ConfigError, match="tpt.sink"):
        load_config(cfg)


def test_explicit_mode_accepts_integer_pair_endpoints(tmp_path):
    cfg = write_minimal_yaml(
        tmp_path,
        features=[
            {
                "name": "explicit",
                "kind": "distances",
                "mode": "explicit",
                "pairs": [[0, 2], [1, 4]],
            }
        ],
    )
    loaded = load_config(cfg)
    assert loaded.features[0].pairs == ((0, 2), (1, 4))


def test_explicit_mode_still_accepts_selection_name_pairs(tmp_path):
    cfg = write_minimal_yaml(
        tmp_path,
        features=[
            {
                "name": "explicit",
                "kind": "distances",
                "mode": "explicit",
                "pairs": [["a", "b"]],
            }
        ],
    )
    loaded = load_config(cfg)
    assert loaded.features[0].pairs == (("a", "b"),)


def test_integer_pair_endpoints_rejected_outside_explicit_mode(tmp_path):
    cfg = write_minimal_yaml(
        tmp_path,
        features=[
            {
                "name": "bad",
                "kind": "distances",
                "mode": "all",
                "pairs": [[0, 2]],
            }
        ],
    )
    with pytest.raises(ConfigError, match="must be a string"):
        load_config(cfg)


def test_pca_decomposition_method_is_rejected(tmp_path):
    cfg = write_minimal_yaml(tmp_path, decomposition={"method": "pca"})
    with pytest.raises(ConfigError, match='only "tica" is implemented in v1'):
        load_config(cfg)


def test_html_report_format_is_rejected(tmp_path):
    cfg = write_minimal_yaml(tmp_path, report={"formats": ["html"]})
    with pytest.raises(ConfigError, match='only "md" is implemented in v1'):
        load_config(cfg)


def test_template_declares_tica_only(tmp_path):
    from pdb_md.msm.config import _TEMPLATE_PATH

    text = _TEMPLATE_PATH.read_text()
    assert "tica | pca" not in text
    assert "tICA only" in text

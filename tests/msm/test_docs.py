"""Documentation contract tests for the MSM docs and README section."""

import ast
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs" / "msm"
TUTORIAL = DOCS / "tutorial"
TUTORIAL_SCRIPTS = (
    "01_synthetic_chain.py",
    "02_alanine_dipeptide.py",
    "03_backend_compare.py",
)

DOC_NAMES = (
    "README.md",
    "00-methodology.md",
    "01-thesis-evidence.md",
    "02-reproduce.md",
    "03-pitfalls.md",
)


def read(name):
    return (DOCS / name).read_text(encoding="utf-8")


def test_all_docs_exist():
    for name in DOC_NAMES:
        assert (DOCS / name).is_file(), "missing docs/msm/{}".format(name)


def test_thesis_evidence_names_and_anchor():
    text = read("01-thesis-evidence.md")
    for thesis in ("王灵燕", "田佳琪", "林梦娜", "宋开元", "郝志强", "崔晓晨"):
        assert thesis in text, "01-thesis-evidence.md must cite {}".format(thesis)
    assert "3.2.4" in text


def test_root_readme_has_msm_section():
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "pdb-md msm" in text
    assert "docs/msm/" in text


def test_docs_readme_links_to_every_doc():
    text = read("README.md")
    for name in DOC_NAMES[1:]:
        assert name in text, "docs/msm/README.md must link to {}".format(name)


def test_well_tempered_metadynamics_formula():
    text = read("00-methodology.md")
    assert "F = -V·γ/(γ-1)" in text
    assert "-V/(1+γ)" not in text


def test_license_disclosure_names_optional_lgpl_dependencies():
    text = read("README.md")
    assert "LGPL" in text
    for name in ("deeptime", "mdtraj", "PyEMMA", "MSMBuilder"):
        assert name in text


def test_docs_do_not_advertise_pca_or_metad_colvar():
    for name in DOC_NAMES:
        text = read(name)
        assert "tica | pca" not in text
    methodology = read("00-methodology.md")
    assert "只接受 HILLS" in methodology


def _check_ignore(path):
    return subprocess.run(
        ["git", "check-ignore", path],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )


def test_tutorial_exists_and_scripts_parse():
    readme = TUTORIAL / "README.md"
    assert readme.is_file(), "missing docs/msm/tutorial/README.md"
    text = readme.read_text(encoding="utf-8")
    assert "01_synthetic_chain.py" in text
    for name in TUTORIAL_SCRIPTS:
        script = TUTORIAL / name
        assert script.is_file(), "missing tutorial script {}".format(name)
        ast.parse(script.read_text(encoding="utf-8"))


def test_docs_msm_is_tracked_but_superpowers_stays_ignored():
    msm = _check_ignore("docs/msm/README.md")
    assert msm.returncode != 0, "docs/msm/README.md must not be git-ignored"

    superpowers = _check_ignore("docs/superpowers/plans/x.md")
    assert superpowers.returncode == 0, "docs/superpowers must stay git-ignored"

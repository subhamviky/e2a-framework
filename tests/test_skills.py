"""Structural checks for skills/ (see tools/validate_skills.py). These do not test agent behaviour."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("validate_skills", ROOT / "tools" / "validate_skills.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)

GOOD = """---
name: sample-skill
description: Does a thing when asked.
---

# Sample
## When to use
x
## When not to use
x
## Procedure
x
## Boundaries
x
## References
x
## Evidence
x
"""


def make(tmp_path, text, name="sample-skill"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "README.md").write_text("# Title\n## Real heading\n", encoding="utf-8")
    d = tmp_path / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    (tmp_path / "skills" / "README.md").write_text(name, encoding="utf-8")
    return tmp_path


def test_repository_skills_are_valid():
    assert vs.check_repo(ROOT) == []


def test_a_good_skill_passes(tmp_path):
    assert vs.check_repo(make(tmp_path, GOOD)) == []


def test_each_defect_is_reported(tmp_path):
    cases = {
        "must equal its directory": GOOD.replace("name: sample-skill", "name: other-name"),
        "missing section '## Boundaries'": GOOD.replace("## Boundaries\nx\n", ""),
        "missing frontmatter": "# no frontmatter",
        "currency amount": GOOD + "\nThe limit is 250.00 EUR.\n",
        "secret or personal": GOOD + "\ncontact someone@example.com\n",
        "link target does not exist": GOOD + "\n[x](../../missing.md)\n",
        "no heading for anchor": GOOD + "\n[x](../../README.md#no-such-heading)\n",
        "description must be": GOOD.replace("description: Does a thing when asked.", "description:"),
    }
    for i, (expected, text) in enumerate(cases.items()):
        root = make(tmp_path / str(i), text)
        found = "\n".join(vs.check_repo(root))
        assert expected in found, (expected, found)


def test_a_skill_missing_from_the_index_is_reported(tmp_path):
    root = make(tmp_path, GOOD)
    (root / "skills" / "README.md").write_text("nothing here", encoding="utf-8")
    assert any("does not list" in p for p in vs.check_repo(root))

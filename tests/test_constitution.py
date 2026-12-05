"""Every file and symbol named in docs/constitution.md must exist, so the index cannot rot silently.

Checks that the links are alive. Whether a test is sufficient for its principle is a review question.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "constitution.md"
REF = re.compile(r"`((?:reference|tests|docs|adapters|tools)/[\w./-]+?)(?:#([^`]+))?`")
LINK = re.compile(r"\]\((\.\./[^)#\s]+)(?:#[^)]*)?\)")


def rows():
    return [l for l in DOC.read_text(encoding="utf-8").splitlines() if re.match(r"^\| C-\d+ \|", l)]


def test_there_is_one_row_per_principle_and_ids_are_unique():
    ids = [re.match(r"^\| (C-\d+) \|", l).group(1) for l in rows()]
    assert len(ids) >= 8 and len(ids) == len(set(ids))


def test_every_enforcement_and_test_link_resolves():
    problems = []
    for line in rows():
        for path, symbol in REF.findall(line):
            target = ROOT / path
            if not target.is_file():
                problems.append(f"{path}: file not found")
            elif symbol and symbol not in target.read_text(encoding="utf-8", errors="replace"):
                problems.append(f"{path}#{symbol}: symbol not found")
    assert not problems, problems


def test_every_principle_names_enforcement_and_a_test():
    for line in rows():
        cells = [c.strip() for c in line.strip("|").split("|")]
        assert len(cells) == 5 and "`" in cells[3] and "`tests/" in cells[4], line[:40]


def test_relative_document_links_resolve():
    for target in set(LINK.findall(DOC.read_text(encoding="utf-8"))):
        assert (DOC.parent / target).resolve().exists(), target

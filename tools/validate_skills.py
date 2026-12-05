#!/usr/bin/env python3
"""Structural checks for the repository's skills (skills/<name>/SKILL.md). Standard library only.

What it checks is structure, not behaviour: whether a skill follows the portable format, links to files that exist,
carries the sections this portfolio requires, and stays free of secrets and copied thresholds. Whether an agent
activates and follows a skill is a separate, observed matter (see skills/README.md).

    python tools/validate_skills.py            # exit 1 and a list of problems if anything is wrong
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
REQUIRED = ["When to use", "When not to use", "Procedure", "Boundaries", "References", "Evidence"]
SECRETS = [r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"ghp_[A-Za-z0-9]{20,}", r"AIza[0-9A-Za-z_-]{30,}",
           r"[\w.+-]+@[\w-]+\.[\w.-]+", r"\.iam\.gserviceaccount\.com"]
AMOUNT = re.compile(r"\b\d[\d,]*\.\d{2}\s?(EUR|USD|GBP)\b")      # a copied policy threshold or sample amount
LINK = re.compile(r"\]\(([^)#\s]+)(?:#([^)]*))?\)")


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lowercase, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    return {slug(m.group(1)) for m in re.finditer(r"^#+\s+(.*)$", path.read_text(encoding="utf-8"), re.M)}


def frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError("missing frontmatter (--- ... ---)")
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2)


def check_skill(path: Path, root: Path = ROOT) -> list[str]:
    problems, where = [], str(path.relative_to(root))
    try:
        meta, body = frontmatter(path.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"{where}: {e}"]
    name, desc = meta.get("name", ""), meta.get("description", "")
    if not NAME.match(name) or len(name) > 64:
        problems.append(f"{where}: name {name!r} must be lowercase letters, digits and hyphens, at most 64")
    if name != path.parent.name:
        problems.append(f"{where}: name {name!r} must equal its directory {path.parent.name!r}")
    if not desc or len(desc) > 1024:
        problems.append(f"{where}: description must be 1 to 1024 characters (is {len(desc)})")
    if len(body.splitlines()) > 500:
        problems.append(f"{where}: body over 500 lines; move detail into references/")
    for section in REQUIRED:
        if not re.search(rf"^##\s+{re.escape(section)}\b", body, re.M):
            problems.append(f"{where}: missing section '## {section}'")
    text = path.read_text(encoding="utf-8")
    for pattern in SECRETS:
        if re.search(pattern, text):
            problems.append(f"{where}: looks like a secret or personal identifier ({pattern})")
    if AMOUNT.search(text):
        problems.append(f"{where}: contains a currency amount; link to the policy instead of copying a number")
    for target, fragment in LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (path.parent / target).resolve()
        if not resolved.exists():
            problems.append(f"{where}: link target does not exist: {target}")
        elif fragment and resolved.suffix == ".md" and fragment not in anchors(resolved):
            problems.append(f"{where}: no heading for anchor #{fragment} in {target}")
    return problems


def check_repo(root: Path = ROOT) -> list[str]:
    skills = sorted((root / "skills").glob("*/SKILL.md"))
    problems = [] if skills else ["no skills found under skills/"]
    index = (root / "skills" / "README.md")
    index_text = index.read_text(encoding="utf-8") if index.exists() else ""
    if not index.exists():
        problems.append("skills/README.md (the index) is missing")
    for s in skills:
        problems += check_skill(s, root)
        if s.parent.name not in index_text:
            problems.append(f"skills/README.md does not list {s.parent.name}")
    return problems


if __name__ == "__main__":
    found = check_repo()
    print("\n".join(found) if found else "skills OK")
    sys.exit(1 if found else 0)

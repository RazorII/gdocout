"""Links and anchors in the repo's Markdown files lead somewhere.

* A relative link points to a file or folder that exists, with the same upper and lower case: GitHub and Linux
  tell them apart, macOS and Windows don't.
* An ``#anchor`` is a heading of the file it points into, by GitHub's rule for turning a heading into an anchor.
* A full address of this repo's own pages is held to the same: its front page shows README.md, and
  ``/blob/main/`` and ``/tree/main/`` show a file or folder.

Links to other sites aren't tried: the tests never use the network. Links and headings in code blocks don't count.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/RazorII/gdocout"
# Folders that hold other people's Markdown, or none: tool caches, virtual environments, build output.
SKIPPED = {"venv", "node_modules", "build", "dist"}

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# [text](target), ![alt](target) and [text](target "title"); a badge inside a link gives both of its targets.
INLINE = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?", re.M)
HTML = re.compile(r"\b(?:href|src)=\"([^\"]+)\"")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$", re.M)


def markdown_files(root: Path) -> list[Path]:
    def ours(p: Path) -> bool:
        folders = p.relative_to(root).parts[:-1]
        return not any(f in SKIPPED or f.startswith(".") and f != ".github" for f in folders)
    return sorted(p for p in root.rglob("*.md") if p.is_file() and ours(p))


def without_fences(text: str) -> str:
    out, fence = [], ""
    for line in text.splitlines():
        m = FENCE.match(line.lstrip() if not fence else line.strip())
        if fence:
            if m and m.group(1).startswith(fence) and not m.group(2).strip():
                fence = ""
        elif m:
            fence = m.group(1)
        else:
            out.append(line)
    return "\n".join(out)


def links(text: str) -> list[str]:
    prose = re.sub(r"(`+)(?!`).+?(?<!`)\1(?!`)", "", without_fences(text))
    return INLINE.findall(prose) + REFERENCE.findall(prose) + HTML.findall(prose)


def anchors(text: str) -> set[str]:
    """GitHub's anchors: the heading as shown, in lower case, without anything but letters, digits, ``_``, ``-`` and
    spaces, each space a hyphen; a heading that comes again gets ``-1``, ``-2``."""
    found: set[str] = set()
    for heading in HEADING.findall(without_fences(text)):
        shown = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>", "", heading)
        shown = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", shown).strip()
        slug = re.sub(r"[^\w\- ]", "", shown.lower()).replace(" ", "-")
        name, n = slug, 0
        while name in found:
            n += 1
            name = f"{slug}-{n}"
        found.add(name)
    return found


def exists(root: Path, rel: str) -> bool:
    """``rel`` is in ``root``, spelled exactly like that on every system."""
    here = root
    for part in Path(rel).parts:
        if not here.is_dir() or part not in os.listdir(here):
            return False
        here = here / part
    return True


def link_problem(root: Path, page: Path, link: str) -> str | None:
    """Why ``link`` on ``page`` leads nowhere; None when it's fine or another site's."""
    target, _, anchor = link.partition("#")
    if target == REPO_URL or target == REPO_URL + "/":
        if anchor == "readme":  # GitHub's own anchor for the README on the front page
            return None
        rel = "README.md"
    elif target.startswith((REPO_URL + "/blob/main/", REPO_URL + "/tree/main/")):
        rel = unquote(target[len(REPO_URL + "/blob/main/"):])
    elif re.match(r"[A-Za-z][A-Za-z0-9+.-]*:|//", target):
        return None
    elif not target:
        rel = page.relative_to(root).as_posix()
    elif target.startswith("/"):
        rel = unquote(target[1:])
    else:
        rel = os.path.normpath(page.parent.relative_to(root) / unquote(target)).replace(os.sep, "/")
    if rel.startswith("../"):
        return f"{link}: outside the repo"
    if not exists(root, rel):
        return f"{link}: there is no {rel}"
    if anchor and rel.endswith(".md"):
        if unquote(anchor) not in anchors((root / rel).read_text(encoding="utf-8")):
            return f"{link}: {rel} has no heading for #{anchor}"
    return None


def link_problems(root: Path) -> list[str]:
    problems = []
    for page in markdown_files(root):
        for link in links(page.read_text(encoding="utf-8")):
            why = link_problem(root, page, link)
            if why:
                problems.append(f"{page.relative_to(root).as_posix()}: {why}")
    return problems


# --- the real files

def test_every_link_and_anchor_leads_somewhere():
    names = {p.relative_to(ROOT).as_posix() for p in markdown_files(ROOT)}
    assert {"README.md", "SUPPORT.md", "CONTRIBUTING.md", "SECURITY.md", "PRIVACY.md", "claude-plugin/README.md",
            "claude-plugin/skills/gdocout/SKILL.md"} <= names
    assert link_problems(ROOT) == []


def test_the_anchors_other_pages_rely_on():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "SUPPORT.md#known-and-planned" in links(readme)
    assert "known-and-planned" in anchors((ROOT / "SUPPORT.md").read_text(encoding="utf-8"))
    # The skill sends people without Claude to https://github.com/RazorII/gdocout#install.
    assert "install" in anchors(readme)


# --- the rules catch what they're for

def _repo(tmp_path: Path, page: str) -> Path:
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("# Example\n\n## Install\n", encoding="utf-8")
    (tmp_path / "docs" / "More.md").write_text("# More\n\n## What's next?\n", encoding="utf-8")
    (tmp_path / "docs" / "page.md").write_text(page, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("link", [
    "More.md", "More.md#whats-next", "../README.md#install", "/docs/More.md", "#here", "../docs", "More.md \"A title\"",
    REPO_URL, f"{REPO_URL}#install", f"{REPO_URL}#readme", f"{REPO_URL}/blob/main/docs/More.md#more",
    f"{REPO_URL}/tree/main/docs", f"{REPO_URL}/issues", "https://example.com/nothing#there", "mailto:a@example.com",
])
def test_good_links_pass(tmp_path: Path, link: str):
    assert link_problems(_repo(tmp_path, f"# Here\n\nSee [this]({link}).\n")) == []


@pytest.mark.parametrize("link, why", [
    ("Gone.md", "there is no docs/Gone.md"),
    ("more.md", "there is no docs/more.md"),
    ("More.md#later", "docs/More.md has no heading for #later"),
    ("More.md#what's-next", "docs/More.md has no heading for #what's-next"),
    ("#there", "docs/page.md has no heading for #there"),
    ("/More.md", "there is no More.md"),
    ("../../README.md", "outside the repo"),
    (f"{REPO_URL}#setup", "README.md has no heading for #setup"),
    (f"{REPO_URL}/blob/main/GONE.md", "there is no GONE.md"),
])
def test_dead_links_are_caught(tmp_path: Path, link: str, why: str):
    assert link_problems(_repo(tmp_path, f"# Here\n\nSee [this]({link}).\n")) == [f"docs/page.md: {link}: {why}"]


def test_links_are_found_in_every_form_but_not_in_code():
    text = ('[![badge](a.svg)](B.md) ![pic](c.png) <a href="d.md">d</a>\n\n[ref]: e.md\n\n'
            "`[x](no.md)` and ``[y](no.md) ` ``\n\n1. A step:\n\n   ```\n   [z](no.md)\n   ```\n\n[last](f.md)\n")
    assert sorted(links(text)) == ["B.md", "a.svg", "c.png", "d.md", "e.md", "f.md"]


def test_anchors_follow_githubs_rule():
    text = ('# <img src="x.png" alt="icon"> gdocout\n\n## What\'s planned\n\n### `--browser` & [more](x.md) ###\n\n'
            "## Again\n\n## Again\n\n```\n# not a heading\n```\n\n## Über_uns 2.0\n")
    assert anchors(text) == {"gdocout", "whats-planned", "--browser--more", "again", "again-1", "über_uns-20"}

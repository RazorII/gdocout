"""install-smoke.yml installs a release the way the skill does, and safely.

* Started by hand only, with a read-only token, no stored secrets and a checkout that keeps no credentials.
* Every action is pinned to a 40-hex commit SHA, with its tag in a comment.
* No run script holds a ``${{ ... }}`` expression: the tag reaches the shell only through an environment variable.
* It reads the pin from the skill with the same pattern the skill writes, and runs on all three systems.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / ".github" / "workflows" / "install-smoke.yml"
SKILL = ROOT / "claude-plugin" / "skills" / "gdocout" / "SKILL.md"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$", re.M)


def run_scripts(text: str) -> list[str]:
    """Each ``run: |`` block's lines, by indentation."""
    blocks, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*(\|)?(.*)$", lines[i])
        if m:
            if not m.group(2):
                blocks.append(m.group(3))
            else:
                ind, body = len(m.group(1)), []
                i += 1
                while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > ind):
                    body.append(lines[i])
                    i += 1
                blocks.append("\n".join(body))
                continue
        i += 1
    return blocks


def test_started_by_hand_read_only_and_no_secrets():
    text = SMOKE.read_text(encoding="utf-8")
    assert re.search(r"^on:\n  workflow_dispatch:", text, re.M)
    assert "pull_request_target" not in text and "secrets." not in text
    assert re.search(r"^permissions:\n  contents: read\n", text, re.M)
    assert "persist-credentials: false" in text


def test_every_action_is_pinned_to_a_commit_with_its_tag():
    uses = USES.findall(SMOKE.read_text(encoding="utf-8"))
    assert uses
    for ref, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.fullmatch(r"\s+#\s*v\d+(\.\d+){0,2}\s*", rest), (ref, rest)


def test_no_run_script_holds_an_expression():
    scripts = run_scripts(SMOKE.read_text(encoding="utf-8"))
    assert len(scripts) >= 4
    for s in scripts:
        assert "${{" not in s, s


def test_it_reads_the_pin_the_skill_writes_and_runs_everywhere():
    text = SMOKE.read_text(encoding="utf-8")
    assert "os: [ubuntu-latest, macos-latest, windows-latest]" in text
    pattern = re.search(r"re\.findall\(r'(.+?)' \+ re\.escape\(wheel\)\s*\+ r'(.+?)', skill\)", text, re.S)
    assert pattern, "the workflow's pin pattern moved"
    wheel = re.search(r"gdocout-\d+\.\d+\.\d+-py3-none-any\.whl", SKILL.read_text(encoding="utf-8")).group(0)
    pins = set(re.findall(pattern.group(1) + re.escape(wheel) + pattern.group(2), SKILL.read_text(encoding="utf-8")))
    assert len(pins) == 1, pins


def test_run_scripts_sees_blocks():
    assert run_scripts("steps:\n  - run: |\n      a\n      b\n  - run: c\n") == ["      a\n      b", "c"]

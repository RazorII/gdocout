"""install-smoke.yml installs a release the way the skill does, and provenance.yml attests a release's wheel; safely.

* install-smoke is started by hand only, with a read-only token, no stored secrets and a checkout that keeps no
  credentials.
* provenance is started only by a published release, with a token that can read the repo and write attestations and
  nothing else, no stored secrets and a checkout that keeps no credentials. It rebuilds the wheel with
  tools/pin_wheel.py, as scripts/release.sh does, and attests it only after its SHA-256 matched the released wheel's.
* In both, every action is pinned to a 40-hex commit SHA, with its tag in a comment.
* In both, no run script holds a ``${{ ... }}`` expression: the tag reaches the shell only through an environment
  variable.
* install-smoke reads the pin from the skill with the same pattern the skill writes, and runs on all three systems.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / ".github" / "workflows" / "install-smoke.yml"
PROVENANCE = ROOT / ".github" / "workflows" / "provenance.yml"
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


@pytest.mark.parametrize("workflow", [SMOKE, PROVENANCE], ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit_with_its_tag(workflow: Path):
    uses = USES.findall(workflow.read_text(encoding="utf-8"))
    assert uses
    for ref, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.fullmatch(r"\s+#\s*v\d+(\.\d+){0,2}\s*", rest), (ref, rest)


@pytest.mark.parametrize("workflow", [SMOKE, PROVENANCE], ids=lambda p: p.name)
def test_no_run_script_holds_an_expression(workflow: Path):
    scripts = run_scripts(workflow.read_text(encoding="utf-8"))
    assert len(scripts) >= 2
    for s in scripts:
        assert "${{" not in s, s


def test_it_runs_the_skills_own_lines_everywhere():
    text = SMOKE.read_text(encoding="utf-8")
    assert "os: [ubuntu-latest, macos-latest, windows-latest]" in text
    assert "shell: bash" in text
    assert "python tools/try_install_lines.py\n" in text, "install-smoke runs the skill's lines as written, no --as"
    ci = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert "tools/try_install_lines.py --as " in ci and "needs: [test, install-lines]" in ci


def test_provenance_runs_on_a_published_release_with_only_three_permissions():
    text = PROVENANCE.read_text(encoding="utf-8")
    assert re.search(r"^on:\n  release:\n    types: \[published\]\n\n", text, re.M)
    assert re.search(r"^permissions:\n  contents: read\n  id-token: write\n  attestations: write\n\n", text, re.M)
    assert len(re.findall(r"^\s*permissions:", text, re.M)) == 1, "no job sets permissions of its own"
    assert "pull_request_target" not in text and "secrets." not in text
    assert "persist-credentials: false" in text


def test_provenance_rebuilds_as_release_sh_does_and_attests_only_a_match():
    text = PROVENANCE.read_text(encoding="utf-8")
    release = (ROOT / "scripts" / "release.sh").read_text(encoding="utf-8")
    assert re.search(r"tools/pin_wheel\.py (--check )?--out ", release), "release.sh builds the wheel with pin_wheel.py"
    steps = ("python tools/pin_wheel.py --out ", "gh release download ", '[ "$rebuilt" = "$released" ]',
             "uses: actions/attest-build-provenance@", "subject-path: ${{ steps.wheel.outputs.path }}")
    at = [text.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), dict(zip(steps, at))
    assert text.count("uses: actions/attest-build-provenance@") == 1


def test_run_scripts_sees_blocks():
    assert run_scripts("steps:\n  - run: |\n      a\n      b\n  - run: c\n") == ["      a\n      b", "c"]

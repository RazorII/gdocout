"""install-smoke.yml installs a release the way the skill does, and provenance.yml attests a release's wheel; safely.

* install-smoke is started by hand only, with a read-only token, no stored secrets and a checkout that keeps no
  credentials.
* provenance is started only by a published release, with no stored secrets and a checkout that keeps no
  credentials. Its rebuild job runs on macOS, where the release wheel is built, with a token that can only read the
  repo: it rebuilds the wheel with tools/pin_wheel.py, as scripts/release.sh does, prints its Python and zlib, and
  checks the SHA-256 against the released wheel's. Only then does the attest job, on Linux, attest that digest; it
  alone can write attestations, and it runs nothing but the attest action.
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


def jobs(text: str) -> dict[str, str]:
    """Each job's block under ``jobs:``, by name."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def permissions(block: str) -> dict[str, str] | None:
    """A job's own ``permissions:`` map; None when it sets none."""
    m = re.search(r"^    permissions:\n((?:      [\w-]+: \w+\n)+)", block, re.M)
    return dict(re.findall(r"^      ([\w-]+): (\w+)$", m.group(1), re.M)) if m else None


def test_provenance_runs_on_a_published_release_and_only_the_attest_job_writes():
    text = PROVENANCE.read_text(encoding="utf-8")
    assert re.search(r"^on:\n  release:\n    types: \[published\]\n\n", text, re.M)
    assert re.search(r"^permissions: \{\}\n", text, re.M), "the workflow grants nothing a job doesn't ask for"
    found = jobs(text)
    assert set(found) == {"rebuild", "attest"}
    rebuild, attest = found["rebuild"], found["attest"]
    # The release wheel is built on macOS, so the rebuild runs there; the image is pinned, not -latest.
    assert re.search(r"^    runs-on: macos-15\n", rebuild, re.M)
    assert permissions(rebuild) == {"contents": "read"}
    assert re.search(r"^    runs-on: ubuntu-24.04\n", attest, re.M) and re.search(r"^    needs: rebuild\n", attest, re.M)
    assert permissions(attest) == {"contents": "read", "id-token": "write", "attestations": "write"}
    assert USES.findall(attest) and len(re.findall(r"^      - ", attest, re.M)) == 1, "the attest job runs one step"
    assert "pull_request_target" not in text and "secrets." not in text
    assert "persist-credentials: false" in rebuild


def test_provenance_rebuilds_as_release_sh_does_and_attests_only_a_match():
    found = jobs(PROVENANCE.read_text(encoding="utf-8"))
    rebuild, attest = found["rebuild"], found["attest"]
    release = (ROOT / "scripts" / "release.sh").read_text(encoding="utf-8")
    assert re.search(r"tools/pin_wheel\.py (--check )?--out ", release), "release.sh builds the wheel with pin_wheel.py"
    steps = ("zlib.ZLIB_RUNTIME_VERSION", "python tools/pin_wheel.py --out ", "gh release download ",
             '[ "$rebuilt" = "$released" ]', 'echo "digest=sha256:$rebuilt" >> "$GITHUB_OUTPUT"')
    at = [rebuild.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), dict(zip(steps, at))
    assert "digest: ${{ steps.wheel.outputs.digest }}" in rebuild
    uses = USES.findall(attest)
    assert len(uses) == 1 and uses[0][0].startswith("actions/attest-build-provenance@")
    assert "subject-digest: ${{ needs.rebuild.outputs.digest }}" in attest
    assert "subject-name: ${{ needs.rebuild.outputs.name }}" in attest


def test_jobs_and_permissions_read_a_workflow():
    text = ("on: push\njobs:\n  a:\n    runs-on: x\n    permissions:\n      contents: read\n      id-token: write\n"
            "    steps:\n      - run: y\n  b-c:\n    steps:\n      - run: z\n")
    found = jobs(text)
    assert list(found) == ["a", "b-c"]
    assert permissions(found["a"]) == {"contents": "read", "id-token": "write"} and permissions(found["b-c"]) is None


def test_run_scripts_sees_blocks():
    assert run_scripts("steps:\n  - run: |\n      a\n      b\n  - run: c\n") == ["      a\n      b", "c"]

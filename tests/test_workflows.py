"""The workflows: what they run, and that they run it safely.

* test.yml tries every push and pull request with a read-only token. Its last job, ci-ok, needs every other job and
  passes only when all of them passed: scripts/release.sh asks for that one check.
* install-smoke.yml tries a published release with the README's own install line. It is started by hand only, with a
  read-only token.
* provenance.yml is started only by a published release. Its rebuild job runs on macOS, where the release wheel is
  built, with a token that can only read the repo: it rebuilds the wheel with tools/build_wheel.py, as
  scripts/release.sh does, prints its Python and zlib, and checks the SHA-256 against the released wheel's. Only then
  does the attest job, on Linux, attest that digest; it alone can write attestations, and it runs nothing but the
  attest action.
* In all three, every action is pinned to a 40-hex commit SHA, with its tag in a comment; no checkout keeps
  credentials; there are no stored secrets; and no run script holds a ``${{ ... }}`` expression, so nothing from
  outside reaches a shell except through an environment variable.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / ".github" / "workflows" / "test.yml"
SMOKE = ROOT / ".github" / "workflows" / "install-smoke.yml"
PROVENANCE = ROOT / ".github" / "workflows" / "provenance.yml"
ALL = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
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


def test_these_are_all_the_workflows():
    assert ALL == sorted([TEST, SMOKE, PROVENANCE])


def test_install_smoke_is_started_by_hand():
    assert re.search(r"^on:\n  workflow_dispatch:\n    inputs:\n", SMOKE.read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("workflow", [TEST, SMOKE], ids=lambda p: p.name)
def test_the_token_is_read_only(workflow: Path):
    text = workflow.read_text(encoding="utf-8")
    assert re.search(r"^permissions:\n  contents: read\n\n", text, re.M)
    assert len(re.findall(r"^\s*permissions:", text, re.M)) == 1, "no job asks for more"


@pytest.mark.parametrize("workflow", ALL, ids=lambda p: p.name)
def test_no_secrets_and_no_credentials_kept(workflow: Path):
    text = workflow.read_text(encoding="utf-8")
    assert "pull_request_target" not in text and "workflow_run" not in text and "secrets." not in text
    steps = re.split(r"^      - ", text, flags=re.M)
    checkouts = [s for s in steps if s.startswith("uses: actions/checkout@")]
    assert checkouts and all("persist-credentials: false" in s for s in checkouts)


@pytest.mark.parametrize("workflow", ALL, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit_with_its_tag(workflow: Path):
    uses = USES.findall(workflow.read_text(encoding="utf-8"))
    assert uses
    for ref, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.fullmatch(r"\s+#\s*v\d+(\.\d+){0,2}\s*", rest), (ref, rest)


@pytest.mark.parametrize("workflow", ALL, ids=lambda p: p.name)
def test_no_run_script_holds_an_expression(workflow: Path):
    scripts = run_scripts(workflow.read_text(encoding="utf-8"))
    assert len(scripts) >= 2
    for s in scripts:
        assert "${{" not in s, s


def jobs(text: str) -> dict[str, str]:
    """Each job's block under ``jobs:``, by name."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def permissions(block: str) -> dict[str, str] | None:
    """A job's own ``permissions:`` map; None when it sets none."""
    m = re.search(r"^    permissions:\n((?:      [\w-]+: \w+\n)+)", block, re.M)
    return dict(re.findall(r"^      ([\w-]+): (\w+)$", m.group(1), re.M)) if m else None


EVERYWHERE = "os: [ubuntu-latest, macos-latest, windows-latest]"


def test_install_smoke_runs_the_readmes_line_everywhere():
    text = SMOKE.read_text(encoding="utf-8")
    assert EVERYWHERE in text and "shell: bash" in text
    assert "python tools/try_install_lines.py\n" in text, "the README's line as written, no --as"


def test_ci_starts_once_for_a_push_and_not_for_a_tag():
    text = TEST.read_text(encoding="utf-8")
    assert re.search(r'^on:\n  push:\n    branches: \["\*\*"\]\n  pull_request:\n  workflow_dispatch:\n\n', text, re.M)


def test_ci_has_these_jobs_and_ci_ok_needs_them_all():
    found = jobs(TEST.read_text(encoding="utf-8"))
    assert list(found) == ["test", "install-lines", "wheel", "python-org", "ci-ok"]
    needs = re.search(r"^    needs: \[(.*)\]$", found["ci-ok"], re.M).group(1).split(", ")
    assert needs == [j for j in found if j != "ci-ok"]
    assert re.search(r"^    if: always\(\)$", found["ci-ok"], re.M), "a skipped ci-ok would look like a missing one"
    assert "RESULTS: ${{ join(needs.*.result, ' ') }}" in found["ci-ok"]
    assert "continue-on-error" not in TEST.read_text(encoding="utf-8"), "a red job must be red"


@pytest.mark.skipif(sys.platform == "win32", reason="ci-ok runs on Linux")
def test_ci_ok_passes_only_when_every_job_passed():
    script, = run_scripts(jobs(TEST.read_text(encoding="utf-8"))["ci-ok"])
    for results, passes in (("success", True), ("success success success", True), ("success failure success", False),
                            ("success success cancelled", False), ("skipped success", False), ("", False)):
        p = subprocess.run([shutil.which("bash"), "-e", "-c", script], env={"RESULTS": results}, stdout=subprocess.DEVNULL)
        assert (p.returncode == 0) is passes, results


def test_ci_runs_the_suite_on_these_pythons():
    test = jobs(TEST.read_text(encoding="utf-8"))["test"]
    assert EVERYWHERE in test and 'python: ["3.9", "3.13", "3.14", "3.15"]' in test
    assert re.search(r'include:\n          - os: ubuntu-24.04\n            python: "3.9"\n', test), "3.9 on Linux"


def test_ci_runs_the_readmes_line_everywhere():
    found = jobs(TEST.read_text(encoding="utf-8"))
    assert EVERYWHERE in found["install-lines"] and "tools/try_install_lines.py --as " in found["install-lines"]


def test_ci_builds_the_wheel_as_provenance_does():
    wheel, rebuild = (jobs(p.read_text(encoding="utf-8"))[j] for p, j in ((TEST, "wheel"), (PROVENANCE, "rebuild")))
    assert "python tools/build_wheel.py\n" in wheel
    for same in (r"runs-on: .*", r"UV_PYTHON: .*", r"uses: astral-sh/setup-uv@.*", r'version: ".*"'):
        assert re.search(same, wheel).group(0) == re.search(same, rebuild).group(0), same


def test_the_python_org_job_checks_the_package_and_proves_its_starting_point():
    job = jobs(TEST.read_text(encoding="utf-8"))["python-org"]
    steps = ("https://www.python.org/ftp/python/", "pkgutil --check-signature", "Python Software Foundation (",
             "sudo installer -pkg ", '["x509_ca"]', "CERTIFICATE_VERIFY_FAILED", "PYTHONPATH=src ")
    at = [job.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), dict(zip(steps, at))
    assert ".command" not in job and "SSL_CERT" not in job
    assert not re.search(r"curl [^\n]*--retry", job), "macOS's curl ends with 0 on a 404 when it's told to retry"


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


def test_provenance_rebuilds_as_release_sh_does_and_attests_only_a_match():
    found = jobs(PROVENANCE.read_text(encoding="utf-8"))
    rebuild, attest = found["rebuild"], found["attest"]
    release = (ROOT / "scripts" / "release.sh").read_text(encoding="utf-8")
    assert "tools/build_wheel.py --out " in release
    steps = ("zlib.ZLIB_RUNTIME_VERSION", "python tools/build_wheel.py --out ", "gh release download ",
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

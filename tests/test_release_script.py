"""scripts/release.sh must stop before anything is tagged or pushed, whatever is wrong.

It runs here in a throwaway repo with a local bare repo as GitHub's git side. Real: git, bash and the script's own
Python helper. Fake: pytest and the wheel tool it calls through ``python3``, ``gh`` and the release scan. Each gate is
failed in turn, and nothing may have been tagged or pushed then.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOREPLY = "1577315+RazorII@users.noreply.github.com"
WHEEL = "gdocout-9.9.9-py3-none-any.whl"
NOTES = "Größer – now for bigger files, too.\n\nSHA-256 of <wheel>: <…>\n"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="releases are cut on macOS; the script needs a POSIX shell")

# Stands in for "$PYTHON". FAIL: a call whose arguments match it (fnmatch) fails.
FAKE_PYTHON = r"""
import fnmatch, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
said = " ".join(args)
with open(os.environ["LOG"], "a", encoding="utf-8") as log:
    log.write("python " + (" ".join([Path(args[0]).name, *args[1:2]]) if args[0].endswith(".py") else said) + "\n")
if os.environ.get("FAIL") and fnmatch.fnmatch(said, os.environ["FAIL"]):
    sys.exit(1)
if args[0].endswith("helper.py"):
    sys.exit(subprocess.run([sys.executable, *args], env=dict(os.environ, PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")).returncode)
if "--junitxml" in args:
    Path(args[args.index("--junitxml") + 1]).write_text(
        '<testsuites><testsuite tests="9" skipped="%s" failures="0" errors="0"/></testsuites>' % os.environ.get("SKIPPED", "0"))
if args[0].endswith("build_wheel.py"):
    out = Path(args[args.index("--out") + 1])
    out.mkdir()
    (out / os.environ.get("BUILDS", "gdocout-9.9.9-py3-none-any.whl")).write_bytes(b"a wheel")
"""

# Stands in for gh, with GitHub's side of the release in a JSON file.
FAKE_GH = r"""
import hashlib, json, os, re, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
file = Path(os.environ["GITHUB"])
hub = json.loads(file.read_text(encoding="utf-8"))
tags = subprocess.run(["git", "tag", "--list"], stdout=subprocess.PIPE).stdout.decode().split()
with open(os.environ["LOG"], "a", encoding="utf-8") as log:
    log.write("gh " + re.sub(r"[0-9a-f]{40}", "HEAD", " ".join(args[:3])) + (" tagged" if tags else "") + "\n")
def value(name):
    return args[args.index(name) + 1]
if args[0] == "api":
    what = args[1][len("repos/RazorII/gdocout/"):]
    if what == "immutable-releases":
        answer = hub["immutable"]
    elif what.startswith("commits/"):
        answer = hub["checks"]
        if isinstance(answer, list):
            answer = {"check_runs": [dict(r, head_sha=r["head_sha"].replace("HEAD", what.split("/")[1])) for r in answer]}
    elif what.startswith("releases?"):
        answer = hub["releases"]
    else:
        answer = [r for r in hub["releases"] if r["id"] == int(what.split("/")[1])][0]
    if isinstance(answer, str):
        sys.exit(answer)
    print(json.dumps(answer))
    sys.exit()
if args[1] == "create":
    assert "--draft" in args and "--verify-tag" in args
    hub["releases"].append({"id": 7, "tag_name": args[2], "draft": True, "assets": [], "notes": ""})
rel = hub["releases"][0]
if "--notes-file" in args:
    rel["notes"] = Path(value("--notes-file")).read_bytes().decode("utf-8")
if args[1] == "upload":
    wheel = Path(args[3])
    rel["assets"].append({"name": wheel.name, "digest": "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()})
if args[1] == "edit":
    assert "--draft=false" in args
    rel.update(draft=False, immutable=True)
file.write_text(json.dumps(hub), encoding="utf-8")
"""

FAKE_SCAN = """#!/bin/sh
echo "scan $1 $(basename "$2") $(basename "$3") $#" >> "$LOG"
cp "$3" "$LOG.scanned"
exit "${SCAN_EXIT:-0}"
"""


def ran(name="ci-ok", status="completed", conclusion="success", head="HEAD", id=1):
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "head_sha": head}


class Release:
    """A repo ready to release 9.9.9, GitHub as a bare repo and a JSON file, and the fakes on the PATH."""

    def __init__(self, tmp: Path):
        self.repo, self.github, self.log = tmp / "repo", tmp / "github.git", tmp / "log.txt"
        self.hub, self.notes, bin_ = tmp / "github.json", tmp / "notes.md", tmp / "bin"
        for d in (self.repo / "scripts", self.repo / "src" / "gdocout", bin_):
            d.mkdir(parents=True)
        for name, code in (("python3", FAKE_PYTHON), ("gh", FAKE_GH)):
            (tmp / f"{name}.py").write_text(code, encoding="utf-8")
            (bin_ / name).write_text(f"#!/bin/sh\nexec '{sys.executable}' -B '{tmp / name}.py' \"$@\"\n", encoding="utf-8")
        (bin_ / "scan").write_text(FAKE_SCAN, encoding="utf-8")
        for f in bin_.iterdir():
            f.chmod(0o755)
        drop = ("PYTHON", "GDOCOUT_RELEASE_STRICT", "PYTHONPATH", "FAIL", "SKIPPED", "BUILDS", "SCAN_EXIT")
        self.env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("GIT_")}
        self.env.update(PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}", LOG=str(self.log),
                        GITHUB=str(self.hub), RELEASE_SCAN="scan --strict")
        self.log.write_text("", encoding="utf-8")
        self.notes.write_text(NOTES, encoding="utf-8")
        self.set(immutable={"enabled": True}, checks=[ran()], releases=[])
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "RazorII")
        self.git("config", "user.email", NOREPLY)
        for key in ("commit.gpgsign", "tag.gpgsign"):
            self.git("config", key, "false")
        shutil.copy(ROOT / "scripts" / "release.sh", self.repo / "scripts" / "release.sh")
        (self.repo / "src" / "gdocout" / "__init__.py").write_text('__version__ = "9.9.8"\n', encoding="utf-8")
        self.commit("the last release")
        self.git("clone", "-q", "--bare", ".", str(self.github))
        self.git("remote", "add", "origin", str(self.github))
        self.released = self.git("rev-parse", "HEAD")
        (self.repo / "src" / "gdocout" / "__init__.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
        self.commit("9.9.9")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, stdout=subprocess.PIPE, env=self.env,
                              encoding="utf-8").stdout.strip()

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def set(self, **what) -> None:
        hub = json.loads(self.hub.read_text(encoding="utf-8")) if self.hub.exists() else {}
        self.hub.write_text(json.dumps({**hub, **what}), encoding="utf-8")

    def run(self, *args: str, **env: str) -> "subprocess.CompletedProcess[str]":
        self.log.write_text("", encoding="utf-8")
        return subprocess.run(["bash", "scripts/release.sh", *(args or ("9.9.9", str(self.notes)))], cwd=str(self.repo),
                              env={**self.env, **env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                              errors="replace")

    def steps(self) -> list:
        return self.log.read_text(encoding="utf-8").splitlines()

    def on_github(self) -> dict:
        refs = [ln.split() for ln in self.git("ls-remote", "origin").splitlines()]
        return {name: sha for sha, name in refs if name.startswith("refs/")}

    def untouched(self) -> bool:
        """No tag here or on GitHub, GitHub's main where it was, and no release."""
        return (self.git("tag", "--list") == "" and self.on_github() == {"refs/heads/main": self.released}
                and json.loads(self.hub.read_text(encoding="utf-8"))["releases"] == [])


@pytest.fixture
def release(tmp_path: Path) -> Release:
    return Release(tmp_path)


def test_a_release_runs_its_gates_in_order_and_publishes_the_wheel_with_its_hash_in_the_notes(release: Release):
    r = release.run()
    assert r.returncode == 0, r.stdout
    order = ["python -m pytest -q -p no:cacheprovider tests/test_release.py",
             "python -m pytest -q -p no:cacheprovider -rs --junitxml", "python helper.py no-skips",
             "python -m pytest -q -p no:cacheprovider", "gh api repos/RazorII/gdocout/immutable-releases",
             "python helper.py immutable", "python build_wheel.py --out",
             "python helper.py wheel", "python helper.py notes", f"scan --strict {WHEEL} release-notes.md 3",
             "gh api repos/RazorII/gdocout/commits/HEAD/check-runs?check_name=ci-ok&per_page=100",
             "python helper.py ci-ok", "gh api repos/RazorII/gdocout/releases?per_page=100 tagged"]
    steps = release.steps()
    assert [s[:len(o)] for s, o in zip(steps, order)] == order, steps
    assert "tests/test_docs.py" in steps[1]
    refs = release.on_github()
    assert refs["refs/heads/main"] == release.git("rev-parse", "HEAD") and "refs/tags/v9.9.9" in refs
    rel, = json.loads(release.hub.read_text(encoding="utf-8"))["releases"]
    sha = hashlib.sha256(b"a wheel").hexdigest()
    assert rel["assets"] == [{"name": WHEEL, "digest": f"sha256:{sha}"}] and not rel["draft"]
    filled = NOTES.replace("<…>", sha)
    assert rel["notes"] == filled and "<wheel>" in filled
    assert Path(f"{release.log}.scanned").read_bytes().decode("utf-8") == filled, "the scan reads what is published"


GATES = {
    "test_release.py": (dict(FAIL="*no:cacheprovider tests/test_release.py"), ""),
    "gate 1: a red repo test": (dict(FAIL="*--junitxml*"), "the repo-level tests didn't run"),
    "gate 1: a skipped repo test": (dict(SKIPPED="1"), "9 tests, 1 skipped"),
    "gate 2: the suite": (dict(FAIL="*no:cacheprovider"), ""),
    "gate 4: the build": (dict(FAIL="*tools/build_wheel.py --out*"), ""),
    "gate 4: another wheel": (dict(BUILDS="gdocout-9.9.8-py3-none-any.whl"), "tools/build_wheel.py built"),
    "gate 5: the release scan": (dict(SCAN_EXIT="1"), "the release scan stopped the release"),
}


@pytest.mark.parametrize("gate", GATES)
def test_each_gate_stops_before_the_tag(release: Release, gate: str):
    env, says = GATES[gate]
    r = release.run(**env)
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert release.untouched()


HUB = {
    "immutable releases off": (dict(immutable={"enabled": False}), "immutable releases are off"),
    "immutable releases unknown": (dict(immutable="HTTP 503"), "couldn't read the immutable-releases setting"),
    "no ci-ok": (dict(checks=[]), "no ci-ok check run on"),
    "only other checks": (dict(checks=[ran(name="wheel")]), "no ci-ok check run on"),
    "ci-ok still running": (dict(checks=[ran(status="in_progress", conclusion=None)]), "hasn't finished (in_progress)"),
    "ci-ok failed": (dict(checks=[ran(conclusion="failure")]), "concluded failure"),
    "ci-ok cancelled": (dict(checks=[ran(conclusion="cancelled")]), "concluded cancelled"),
    "ci-ok green on another commit": (dict(checks=[ran(head="0" * 40)]), "no ci-ok check run on"),
    "ci-ok green, then red": (dict(checks=[ran(id=5), ran(id=9, conclusion="failure"), ran(id=4)]), "concluded failure"),
    "commit not on GitHub": (dict(checks="gh: Not Found (HTTP 404)"), "GitHub has no commit"),
    "checks unreadable": (dict(checks="gh: Bad gateway (HTTP 502)"), "couldn't read the check runs"),
}


@pytest.mark.parametrize("answer", HUB)
def test_githubs_answers_stop_it_before_the_tag(release: Release, answer: str):
    hub, says = HUB[answer]
    release.set(**hub)
    r = release.run()
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert release.untouched()


@pytest.mark.parametrize("notes, says", [
    (b"Nothing to fill in, <wheel>\n", "have no"), ("<…> and <…>\n".encode("utf-8"), "still have a"),
    (b"<...>\n", "have no"), (b"\xff <\xe2\x80\xa6>\n", "as UTF-8")], ids=["no mark", "two marks", "three dots", "not UTF-8"])
def test_release_notes_that_cant_be_filled_in_stop_it(release: Release, notes: bytes, says: str):
    release.notes.write_bytes(notes)
    r = release.run()
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert release.untouched()


def test_the_notes_are_utf_8_whatever_the_locale(release: Release):
    """The fake python3 also keeps Python from switching to UTF-8 by itself. Stopped at gate 6, after the scan."""
    release.set(checks=[])
    r = release.run(LC_ALL="C", LANG="C")
    assert r.returncode != 0 and "no ci-ok check run on" in r.stdout, r.stdout
    notes = Path(f"{release.log}.scanned").read_bytes().decode("utf-8")
    assert notes.startswith("Größer –") and "<…>" not in notes


@pytest.mark.parametrize("args, env, says", [
    ((), {}, "usage: "), (("9.9.9",), {}, "usage: "), (("9.9.9", "NOTES", "more"), {}, "usage: "),
    (("v9.9.9", "NOTES"), {}, "not a version"), (("9.9.9", "nowhere.md"), {}, "no release notes at "),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": ""}, "RELEASE_SCAN is unset or empty"),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": "no-such-command"}, "command isn't found"),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": "scan\nscan"}, "more than one line"),
], ids=["nothing", "no notes", "too much", "v9.9.9", "notes missing", "no scan", "scan not found", "scan on two lines"])
def test_a_wrong_command_line_runs_nothing(release: Release, args: tuple, env: dict, says: str):
    given = [str(release.notes) if a == "NOTES" else a for a in args]
    r = subprocess.run(["bash", "scripts/release.sh", *given], cwd=str(release.repo), env={**release.env, **env},
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert release.steps() == [] and release.untouched()


def test_the_state_of_the_checkout_stops_it(release: Release):
    for do, undo, says in (
            (("config", "user.name", "Someone"), ("config", "user.name", "RazorII"), "must be by RazorII"),
            (("config", "user.email", "x@example.org"), ("config", "user.email", NOREPLY), "must carry "),
            (("checkout", "-q", "-b", "rc"), ("checkout", "-q", "main"), "release from main: this checkout is on rc")):
        release.git(*do)
        r = release.run()
        assert r.returncode != 0 and says in r.stdout, r.stdout
        assert release.untouched()
        release.git(*undo)
    (release.repo / "left.txt").write_text("x", encoding="utf-8")
    r = release.run()
    assert r.returncode != 0 and "commit everything first" in r.stdout and release.untouched()


def test_a_refused_push_leaves_github_alone_and_the_next_run_finishes(release: Release):
    hook = release.github / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    r = release.run()
    assert r.returncode != 0 and release.on_github() == {"refs/heads/main": release.released}, r.stdout
    tag = release.git("rev-parse", "refs/tags/v9.9.9")
    hook.unlink()
    r = release.run()
    assert r.returncode == 0, r.stdout
    assert release.on_github()["refs/tags/v9.9.9"] == tag, "the same tag, not a new one"
    r = release.run()
    assert r.returncode == 0 and not [s for s in release.steps() if s.startswith("gh release")], "nothing left to do"


def test_a_tag_somewhere_else_is_never_replaced(release: Release):
    """It gets that far although ci-ok was red once on this commit: the newest run counts."""
    release.set(checks=[ran(id=4, conclusion="failure"), ran(id=9)])
    release.git("tag", "-a", "v9.9.9", "-m", "old", release.released)
    r = release.run()
    assert r.returncode != 0 and "it is never replaced" in r.stdout, r.stdout
    assert release.on_github() == {"refs/heads/main": release.released}


def test_a_draft_from_an_earlier_run_gets_these_notes(release: Release):
    release.set(releases=[{"id": 7, "tag_name": "v9.9.9", "draft": True, "assets": [], "notes": "old"}])
    r = release.run()
    assert r.returncode == 0, r.stdout
    rel, = json.loads(release.hub.read_text(encoding="utf-8"))["releases"]
    assert rel["notes"].startswith("Größer") and [a["name"] for a in rel["assets"]] == [WHEEL]

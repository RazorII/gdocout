"""scripts/release.sh must stop before anything is tagged or pushed, whatever is wrong.

It runs here in a throwaway repo with a local bare repo as GitHub's git side. Real: git, bash and the script's own
Python helper. Fake: pytest and the wheel tool it calls through ``python3``, ``gh``, ``sleep`` and the release scan.
Each gate is failed in turn, and nothing may have been tagged or pushed then.

``git`` goes through a small wrapper: it answers ``git remote get-url`` with GitHub's address, because the script takes
no other, and passes everything else on. The wrapper, ``gh``, ``python3`` and the scan can also run some shell of a
test's own at one moment (``Release.at``), to change the checkout under the script or to make a command fail.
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
ORIGIN = "https://github.com/RazorII/gdocout.git"
WHEEL = "gdocout-9.9.9-py3-none-any.whl"
SHA = hashlib.sha256(b"a wheel").hexdigest()
# As the real ones are written: only the wheel's file name names the version.
NOTES = f"Größer – now for <bigger> files, too.\n\nSHA-256 of `{WHEEL}`: `<…>`\n"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="releases are cut on macOS; the script needs a POSIX shell")

# In front of every fake: when "<name> <arguments>" matches the pattern $WHEN for the first time, run $DO.
MOMENT = r"""#!/bin/sh
name=${0##*/}
case "$name $*" in $WHEN) if [ ! -e "$LOG.done" ]; then : > "$LOG.done"; PATH=$REAL_PATH; eval "$DO"; fi ;; esac
"""
FAKE_GIT = MOMENT + r"""
case "$*" in
  "remote get-url"*"--push"*) [ -z "$PUSH_URL" ] || { echo "$PUSH_URL"; exit; } ;;
  "remote get-url"*) [ -z "$FETCH_URL" ] || { echo "$FETCH_URL"; exit; } ;;
  *" push "*) echo "git $*" >> "$LOG" ;;
esac
PATH=$REAL_PATH
exec git "$@"
"""
FAKE_SCAN = MOMENT + r"""
echo "scan $1 $(basename "$2") $(basename "$3") $#" >> "$LOG"
cp "$3" "$LOG.scanned"
exit "${SCAN_EXIT:-0}"
"""

# Stands in for "$PYTHON". FAIL: a call whose arguments match it (fnmatch) fails. SUITE: pytest's report.
FAKE_PYTHON = r"""
import fnmatch, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
said = " ".join(args)
with open(os.environ["LOG"], "a", encoding="utf-8") as log:
    strict = "strict " if os.environ.get("GDOCOUT_RELEASE_STRICT") == "1" else ""
    log.write(strict + "python " + (" ".join([Path(args[0]).name, *args[1:3]]) if args[0].endswith(".py") else said) + "\n")
if "--junitxml" in args and os.environ.get("SUITE"):
    Path(args[args.index("--junitxml") + 1]).write_text("<testsuites><testsuite %s/></testsuites>" % os.environ["SUITE"])
if os.environ.get("FAIL") and fnmatch.fnmatch(said, os.environ["FAIL"]):
    sys.exit(1)
if args[0].endswith("helper.py"):
    sys.exit(subprocess.run([sys.executable, *args], env=dict(os.environ, PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")).returncode)
if args[0].endswith("build_wheel.py"):
    out = Path(args[args.index("--out") + 1])
    out.mkdir()
    (out / os.environ.get("BUILDS", "gdocout-9.9.9-py3-none-any.whl")).write_bytes(b"a wheel")
"""

# Stands in for gh, with GitHub's side of the release in a JSON file. An answer that is text is gh failing with it.
FAKE_GH = r"""
import hashlib, json, os, re, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
file = Path(os.environ["GITHUB"])
hub = json.loads(file.read_text(encoding="utf-8"))
with open(os.environ["LOG"], "a", encoding="utf-8") as log:
    log.write("gh " + re.sub(r"[0-9a-f]{40}", "HEAD", " ".join(args[:3])) + "\n")
def on(rows, sha):
    return rows if isinstance(rows, str) else [dict(r, head_sha=r["head_sha"].replace("HEAD", sha)) for r in rows]
if args[0] == "api":
    what = args[1][len("repos/RazorII/gdocout/"):]
    sha = (re.findall(r"[0-9a-f]{40}", what) or [""])[0]
    if what == "immutable-releases":
        answer = hub["immutable"]
    elif what.startswith("actions/workflows/test.yml/runs?head_sha="):
        answer = on(hub["runs"], sha)
        answer = answer if isinstance(answer, str) else {"workflow_runs": answer}
    elif what.startswith("commits/"):
        answer = on(hub["checks"], sha)
        answer = answer if isinstance(answer, str) else {"total_count": hub.get("total", len(answer)), "check_runs": answer}
    elif what.startswith("check-runs/"):
        answer = hub["said"][what.split("/")[1]]
    elif what.startswith("releases?"):
        answer = hub["releases"]
    else:
        answer = [r for r in hub["releases"] if r["id"] == int(what.split("/")[1])][0]
        for a in answer["assets"]:              # GitHub works the digest out after a few looks
            if a.get("looks"):
                a["looks"] -= 1
                a["digest"] = a["digest"] if a["looks"] else a["soon"]
        file.write_text(json.dumps(hub), encoding="utf-8")
    if isinstance(answer, str):
        sys.exit(answer)
    print(json.dumps(answer))
    sys.exit()
if args[1] == "create":
    assert "--draft" in args and "--verify-tag" in args
    hub["releases"].append({"id": 7, "tag_name": args[2], "draft": True, "assets": []})
rel = hub["releases"][0]
for flag, key in (("--title", "name"), ("--notes-file", "notes")):
    if flag in args:
        rel[key] = args[args.index(flag) + 1]
if "--notes-file" in args:
    rel["notes"] = Path(rel["notes"]).read_bytes().decode("utf-8")
if args[1] == "upload":
    wheel = Path(args[3])
    asset = {"name": wheel.name, "digest": "sha256:" + hub.get("arrives", hashlib.sha256(wheel.read_bytes()).hexdigest())}
    if hub.get("looks"):
        asset = {"name": wheel.name, "digest": None, "soon": asset["digest"], "looks": hub["looks"]}
    rel["assets"].append(asset)
if args[1] == "edit":
    assert "--draft=false" in args
    rel.update(draft=False, immutable=hub["publishes"])
    if "--prerelease=false" in args:
        rel["prerelease"] = False
file.write_text(json.dumps(hub), encoding="utf-8")
"""


def ran(name="ci-ok", status="completed", conclusion="success", head="HEAD", id=1, app="github-actions"):
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "head_sha": head, "app": {"slug": app}}


WHEEL_JOB = ran("wheel", id=2)
GREEN = dict(immutable={"enabled": True}, runs=[ran("test")], checks=[WHEEL_JOB, ran()],
             said={"1": [{"title": "", "message": "x"}, {"title": "wheel", "message": f"{SHA}  {WHEEL}"}]},
             releases=[], publishes=True)


def draft(**more) -> dict:
    return {"id": 7, "tag_name": "v9.9.9", "draft": True, "assets": [], "notes": "old", **more}


class Release:
    """A repo ready to release 9.9.9, GitHub as a bare repo and a JSON file, and the fakes on the PATH."""

    def __init__(self, tmp: Path):
        self.repo, self.github, self.log = tmp / "repo", tmp / "github.git", tmp / "log.txt"
        self.hub, self.notes = tmp / "github.json", tmp / "notes.md"
        ours = ("PYTHON", "GDOCOUT_RELEASE_STRICT", "PYTHONPATH", "FAIL", "SUITE", "BUILDS", "SCAN_EXIT")
        self.env = {k: v for k, v in os.environ.items() if k not in ours and not k.startswith("GIT_")}
        self.env.update(PATH=f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", REAL_PATH=os.environ["PATH"],
                        LOG=str(self.log), GITHUB=str(self.hub), RELEASE_SCAN="scan --strict", WHEN="", DO="",
                        FETCH_URL=ORIGIN, PUSH_URL=ORIGIN, SUITE='tests="9" skipped="0" failures="0" errors="0"')

    def prepare(self) -> None:
        """Once for all tests; each one gets a copy."""
        bin_ = self.repo.parent / "bin"
        for d in (self.repo / "src" / "gdocout", bin_):
            d.mkdir(parents=True)
        for name, code in (("python3", FAKE_PYTHON), ("gh", FAKE_GH)):
            (bin_ / f"{name}.py").write_text(code, encoding="utf-8")
            (bin_ / name).write_text(f"{MOMENT}exec '{sys.executable}' -S -B \"$0.py\" \"$@\"\n", encoding="utf-8")
        for name, code in (("git", FAKE_GIT), ("scan", FAKE_SCAN), ("sleep", '#!/bin/sh\necho sleep >> "$LOG"\n')):
            (bin_ / name).write_text(code, encoding="utf-8")
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.name", "RazorII"), ("user.email", NOREPLY), ("commit.gpgsign", "false"),
                           ("tag.gpgsign", "false"), ("gc.auto", "0"), ("maintenance.auto", "false")):
            self.git("config", key, value)
        (self.repo / "scripts").mkdir()
        for script in ("release.sh", "release_plugin.sh"):
            shutil.copy(ROOT / "scripts" / script, self.repo / "scripts" / script)
        (self.repo / "tests").mkdir()                 # release.sh looks there for the strict mode's name
        (self.repo / "tests" / "test_docs.py").write_text("GDOCOUT_RELEASE_STRICT\n", encoding="utf-8")
        self.version("9.9.8")
        self.commit("the last release")
        self.git("clone", "-q", "--bare", ".", "../github.git")
        self.git("remote", "add", "origin", "../github.git")
        self.version("9.9.9")
        self.commit("9.9.9")
        self.notes.write_text(NOTES, encoding="utf-8")
        self.hub.write_text(json.dumps(GREEN), encoding="utf-8")

    def version(self, v: str) -> None:
        (self.repo / "src" / "gdocout" / "__init__.py").write_text(f'__version__ = "{v}"\n', encoding="utf-8")

    def git(self, *args: str, **env: str) -> str:
        """The test's own git: past the wrapper, not past anything the user has on the PATH."""
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, stdout=subprocess.PIPE,
                              env={**self.env, "PATH": self.env["REAL_PATH"], **env}, encoding="utf-8").stdout.strip()

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def set(self, **what) -> None:
        self.hub.write_text(json.dumps({**self.state(), **what}), encoding="utf-8")

    def state(self) -> dict:
        return json.loads(self.hub.read_text(encoding="utf-8"))

    def at(self, when: str, do: str) -> None:
        self.env.update(WHEN=when, DO=do)

    def run(self, *args: str, **env: str) -> "subprocess.CompletedProcess[str]":
        self.log.write_text("", encoding="utf-8")
        return subprocess.run(["bash", "scripts/release.sh", *args], cwd=str(self.repo), env={**self.env, **env},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")

    def release(self, **env: str) -> "subprocess.CompletedProcess[str]":
        return self.run("9.9.9", str(self.notes), **env)

    def refused(self, says: str, **env: str) -> str:
        """It stops, says so, and there is no tag here or on GitHub, GitHub's main hasn't moved and there's no release."""
        before, had = self.on_github(), self.state()["releases"]
        r = self.release(**env)
        assert r.returncode != 0 and says in r.stdout, r.stdout
        assert self.git("tag", "--list") == "" and self.on_github() == before and self.state()["releases"] == had
        return r.stdout

    def steps(self) -> list:
        return self.log.read_text(encoding="utf-8").splitlines()

    def on_github(self) -> dict:
        refs = [ln.split() for ln in self.git("ls-remote", str(self.github)).splitlines()]
        return {name: sha for sha, name in refs if name.startswith("refs/")}


@pytest.fixture(scope="module")
def ready(tmp_path_factory) -> Path:
    tmp = tmp_path_factory.mktemp("ready")
    Release(tmp).prepare()
    return tmp


@pytest.fixture(scope="module")
def after(ready: Path, tmp_path_factory) -> tuple:
    """One whole release, for the tests that look at it or go on from it."""
    tmp = tmp_path_factory.mktemp("after") / "x"
    shutil.copytree(ready, tmp)
    r = Release(tmp)
    r.git("tag", "-a", "private-note", "-m", "x", "HEAD~1")
    r.git("config", "push.followTags", "true")
    done = r.release()
    assert done.returncode == 0, done.stdout
    return tmp, r.steps(), r.on_github()


def copy_of(folder: Path, tmp_path: Path) -> Release:
    shutil.copytree(folder, tmp_path / "x")
    return Release(tmp_path / "x")


@pytest.fixture
def release(ready: Path, tmp_path: Path) -> Release:
    return copy_of(ready, tmp_path)


@pytest.fixture
def pushed(after: tuple, tmp_path: Path) -> Release:
    """The tag and main are on GitHub, and there's no release yet. Nothing is left to push, so no push is run."""
    r = copy_of(after[0], tmp_path)
    r.set(releases=[])
    r.at("git *push --atomic*", "exit 0")
    return r


def test_release_plugin_sh_has_gdocouts_settings_and_gates():
    """scripts/release.sh is the same file in every plugin; tests/test_release_master.py tests it."""
    text = (ROOT / "scripts/release_plugin.sh").read_text(encoding="utf-8")
    lines = [ln.split("  #")[0].rstrip() for ln in text.splitlines()]
    assert [ln for ln in lines if ln[:1].islower() and "=" in ln and "()" not in ln] == [
        'plugin=gdocout',
        'repo_tests=(tests/test_release.py tests/test_release_master.py tests/test_plugin_folder.py tests/test_build_wheel.py tests/test_docs.py tests/test_workflows.py)',
        'strict_env=(GDOCOUT_RELEASE_STRICT=1)',
        'allowed_skip=""',
        'bench_history=no',
        'github_ci=yes',
        'github_wheel=yes',
        'notes_file=yes',
    ]
    gates = text[text.index("gate_environment()"):]
    assert [ln.strip() for ln in gates.splitlines() if ln.strip() and not ln.strip().startswith("#")] == [
        'gate_environment() { nothing; }',
        'gate_before_tests() { nothing; }',
        'gate_after_tests() {',
        '"$py" -m pytest -q -p no:cacheprovider',
        '}',
        'after_publish() { nothing; }',
    ]


def test_a_release_runs_its_gates_in_order(after: tuple):
    tmp, steps, _ = after
    head = Release(tmp).git("rev-parse", "HEAD")
    build = f"python build_wheel.py --commit {head}"
    order = ["python - gdocout", "python -m pytest -q -p no:cacheprovider tests/test_release.py",
             "strict python -m pytest -q -p no:cacheprovider -rs --junitxml", "python helper.py no-skips",
             "python -m pytest -q -p no:cacheprovider", "gh api repos/RazorII/gdocout/immutable-releases",
             "python helper.py immutable",
             "gh api repos/RazorII/gdocout/actions/workflows/test.yml/runs?head_sha=HEAD&per_page=100",
             "python helper.py ci-done", "gh api repos/RazorII/gdocout/commits/HEAD/check-runs?per_page=100",
             "python helper.py ci-green", build, build, "python helper.py wheel", "python helper.py wheel",
             "gh api repos/RazorII/gdocout/check-runs/1/annotations", "python helper.py same-wheel",
             "python helper.py notes", f"scan --strict {WHEEL} release-notes.md 3",
             f"git -c push.followTags=false push --atomic origin {head}:refs/heads/main refs/tags/v9.9.9",
             "gh api repos/RazorII/gdocout/releases?per_page=100"]
    assert [s[:len(o)] for s, o in zip(steps, order)] == order, steps
    assert "tests/test_docs.py" in steps[2] and "tests/test_plugin_folder.py" in steps[2]


def test_a_release_pushes_main_and_its_tag_and_publishes_the_wheel_with_its_hash_in_the_notes(after: tuple):
    tmp, _, refs = after
    r = Release(tmp)
    tag = r.git("rev-parse", "refs/tags/v9.9.9")
    assert refs == {"refs/heads/main": r.git("rev-parse", "HEAD"), "refs/tags/v9.9.9": tag,
                    "refs/tags/v9.9.9^{}": r.git("rev-parse", "HEAD")}, "main and the tag, and no other tag"
    assert r.git("for-each-ref", "--format=%(contents)", "refs/tags/v9.9.9") == "gdocout 9.9.9"
    rel, = r.state()["releases"]
    assert rel["assets"] == [{"name": WHEEL, "digest": f"sha256:{SHA}"}] and rel["name"] == "gdocout 9.9.9"
    assert rel["draft"] is False and rel["prerelease"] is False
    filled = NOTES.replace("<…>", SHA)
    assert rel["notes"] == filled and "<bigger>" in filled
    assert Path(f"{r.log}.scanned").read_bytes().decode("utf-8") == filled, "the scan reads what is published"


GATES = {
    "test_release.py": (dict(FAIL="*no:cacheprovider tests/test_release.py"), ""),
    "gate 1: no report": (dict(FAIL="*--junitxml*", SUITE=""), "the repo-level tests didn't run (pytest exit 1)"),
    "gate 1: no tests": (dict(SUITE='tests="0"'), "must all run and pass: 0 tests"),
    "gate 1: a red repo test": (dict(SUITE='tests="9" failures="1"'), "9 tests, 0 skipped, 1 failed"),
    "gate 1: pytest fails with a good report": (dict(FAIL="*--junitxml*"), "0 failed, 0 errors (pytest exit 1)"),
    "gate 1: a skipped repo test": (dict(SUITE='tests="9" skipped="1"'), "9 tests, 1 skipped"),
    "gate 2: the suite": (dict(FAIL="*no:cacheprovider"), ""),
    "gate 4: the build": (dict(FAIL="*tools/build_wheel.py --commit*"), ""),
    "gate 4: another wheel": (dict(BUILDS="gdocout-9.9.8-py3-none-any.whl"), "tools/build_wheel.py built"),
    "gate 5: the release scan": (dict(SCAN_EXIT="1"), "the release scan stopped the release"),
}


@pytest.mark.parametrize("gate", GATES)
def test_each_gate_stops_before_the_tag(release: Release, gate: str):
    env, says = GATES[gate]
    release.refused(says, **env)


HUB = {
    "immutable releases off": (dict(immutable={"enabled": False}), "immutable releases are off"),
    "immutable releases unknown": (dict(immutable="HTTP 503"), "couldn't read the immutable-releases setting"),
    "no CI run": (dict(runs=[]), "test.yml hasn't run on"),
    "a CI run on another commit": (dict(runs=[ran("test", head="0" * 40)]), "test.yml hasn't run on"),
    "a second CI run going": (dict(runs=[ran("test"), ran("test", status="queued", conclusion=None)]), "still running on"),
    "CI runs unreadable": (dict(runs="gh: Bad gateway (HTTP 502)"), "couldn't read test.yml's runs"),
    "no ci-ok": (dict(checks=[]), "no ci-ok check run by GitHub Actions on"),
    "only other checks": (dict(checks=[ran(name="wheel")]), "no ci-ok check run"),
    "ci-ok by another app": (dict(checks=[WHEEL_JOB, ran(id=5, conclusion="failure"), ran(id=9, app="someone-else")]), "concluded failure"),
    "ci-ok still running": (dict(checks=[WHEEL_JOB, ran(status="in_progress", conclusion=None)]), "hasn't finished (in_progress)"),
    "ci-ok failed": (dict(checks=[WHEEL_JOB, ran(conclusion="failure")]), "concluded failure"),
    "ci-ok cancelled": (dict(checks=[WHEEL_JOB, ran(conclusion="cancelled")]), "concluded cancelled"),
    "ci-ok green on another commit": (dict(checks=[ran(head="0" * 40)]), "no ci-ok check run"),
    "ci-ok green, then red": (dict(checks=[WHEEL_JOB, ran(id=5), ran(id=9, conclusion="failure"), ran(id=4)]), "concluded failure"),
    "ci-ok red, then green": (dict(checks=[WHEEL_JOB, ran(id=5, conclusion="failure"), ran(id=9)]), "run its failed jobs again on GitHub"),
    "a red test job, green ci-ok": (dict(checks=[WHEEL_JOB, ran(), ran("test (macos-15)", id=3, conclusion="failure")]), "test (macos-15) on"),
    "no wheel job": (dict(checks=[ran()]), "no wheel check run"),
    "a cut-off list of checks": (dict(total=101), "listed only 2"),
    "commit not on GitHub": (dict(checks="gh: Not Found (HTTP 404)"), "GitHub has no commit"),
    "checks unreadable": (dict(checks="gh: Bad gateway (HTTP 502)"), "couldn't read the check runs"),
    "CI's wheel unknown": (dict(said={"1": [{"title": "", "message": f"{SHA}  {WHEEL}"}]}), "has 0 annotations titled wheel"),
    "CI's wheel empty": (dict(said={"1": [{"title": "wheel", "message": ""}]}), "has 0 annotations titled wheel"),
    "CI built another wheel": (dict(said={"1": [{"title": "wheel", "message": f"{'0' * 64}  {WHEEL}"}]}), "GitHub's Mac built another wheel"),
}


@pytest.mark.parametrize("answer", HUB)
def test_githubs_answers_stop_it_before_the_tag(release: Release, answer: str):
    hub, says = HUB[answer]
    release.set(**hub)
    release.refused(says)


COMMIT = "git commit -q --allow-empty -m 'not checked by anyone'"


@pytest.mark.parametrize("when, do, says", [
    ("python3 -m pytest -q -p no:cacheprovider", COMMIT, "by the time the wheel was built"),
    ("scan *", COMMIT, "right before the tag"),
    ("gh *annotations*", COMMIT, "right before the tag"),
    ("gh *annotations*", "git checkout -q -b other", "now it's other at"),
    ("scan *", "echo x > left.txt", "with uncommitted changes"),
], ids=["a commit during the suite", "a commit during the scan", "a commit while GitHub is asked", "another branch", "a new file"])
def test_a_checkout_that_changes_meanwhile_stops_it(release: Release, when: str, do: str, says: str):
    release.at(when, do)
    said = release.refused("this checkout changed while the release ran")
    assert says in said and Path(f"{release.log}.done").exists()
    assert ("scan" in " ".join(release.steps())) is (says != "by the time the wheel was built")


def test_a_commit_as_the_tag_is_made_is_neither_tagged_nor_pushed(release: Release):
    """The last moment. The push is left out here, so this also shows that a tag missing on GitHub stops it."""
    checked = release.git("rev-parse", "HEAD")
    release.at("git tag -a*", COMMIT)
    fake = release.repo.parent / "bin" / "git"
    fake.write_text(fake.read_text(encoding="utf-8").replace('>> "$LOG" ;;', '>> "$LOG"; exit ;;'), encoding="utf-8")
    r = release.release()
    assert r.returncode != 0 and "v9.9.9 did not reach GitHub" in r.stdout, r.stdout
    assert release.git("rev-parse", "HEAD") != checked == release.git("rev-parse", "v9.9.9^{commit}")
    assert f" {checked}:refs/heads/main " in release.steps()[-1]


@pytest.mark.parametrize("when, says", [
    ("git status*", "fatal: broken"), ("git log*", "fatal: broken"),
    ("git ls-remote --exit-code --heads*", "couldn't ask GitHub for its main branch (git ls-remote exit 128)"),
], ids=["status", "log", "ls-remote"])
def test_a_git_that_fails_stops_it(release: Release, when: str, says: str):
    release.at(when, "echo 'fatal: broken' >&2; exit 128")
    release.refused(says)


@pytest.mark.parametrize("urls", [
    dict(FETCH_URL="https://github.com/RazorII/another.git"), dict(PUSH_URL="git@github.com:Someone/gdocout.git"),
    dict(PUSH_URL="../github.git"), dict(PUSH_URL=f"{ORIGIN}\n../github.git")], ids=["fetch", "push", "a folder", "two"])
def test_an_origin_that_isnt_the_repo_on_github_stops_it(release: Release, urls: dict):
    release.refused("origin must be GitHub's RazorII/gdocout", **urls)


def test_a_second_push_address_in_gits_settings_stops_it(release: Release):
    """git's own answer here, not the wrapper's: it leaves out all but the first address unless it's asked for all.
    git ls-remote, the next step, fails, so nothing asks GitHub if the script goes on."""
    for args in (("remote.origin.url", ORIGIN), ("remote.origin.pushurl", ORIGIN), ("--add", "remote.origin.pushurl", "../github.git")):
        release.git("config", *args)
    release.at("git ls-remote*", "exit 1")
    release.refused("origin must be GitHub's RazorII/gdocout", FETCH_URL="", PUSH_URL="")


@pytest.mark.parametrize("who", ["GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"])
def test_someone_elses_commit_stops_it(release: Release, who: str):
    release.git("commit", "-q", "--allow-empty", "-m", "x", **{who: "someone"})
    release.git("commit", "-q", "--allow-empty", "-m", "RazorII's own on top")
    release.refused("commits and the tag must be by RazorII")


@pytest.mark.parametrize("do, says", [
    (("config", "user.name", "Someone"), "must be by RazorII"), (("config", "user.email", "x@example.org"), "must be by RazorII"),
    (("checkout", "-q", "-b", "rc"), "release from main: this checkout is on rc"),
    (("checkout", "-q", "--detach"), "release from main: this checkout is on a detached HEAD"),
], ids=["name", "email", "another branch", "no branch"])
def test_the_state_of_the_checkout_stops_it(release: Release, do: tuple, says: str):
    release.git(*do)
    release.refused(says)


def test_an_untracked_file_stops_it_even_when_git_is_told_to_hide_it(release: Release):
    release.git("config", "status.showUntrackedFiles", "no")
    (release.repo / "left.txt").write_text("x", encoding="utf-8")
    release.refused("commit everything first")


def test_a_main_on_github_that_went_on_stops_it(release: Release):
    release.git("checkout", "-q", "-b", "merged", "HEAD~1")
    release.git("commit", "-q", "--allow-empty", "-m", "a merged pull request")
    release.git("checkout", "-q", "main")
    release.git("-C", str(release.github), "fetch", "-q", str(release.repo), "merged:main")
    release.refused("GitHub's main has commits this checkout lacks")


def test_another_version_than_the_codes_stops_it(release: Release):
    r = release.run("9.9.8", str(release.notes))
    assert r.returncode != 0 and "src/gdocout/__init__.py is not at 9.9.8" in r.stdout and release.steps() == []


@pytest.mark.parametrize("notes, says", [
    (b"9.9.9: nothing to fill in, <wheel>\n", "have no"), ("9.9.9: <…> and <…>\n".encode("utf-8"), "still have a"),
    (b"9.9.9: <...>\n", "have no"), (b"9.9.9 \xff <\xe2\x80\xa6>\n", "as UTF-8"),
    ("gdocout 9.9.8, not 19.9.9 or 9.9.9.1: <…>\n".encode("utf-8"), "don't name 9.9.9"),
    ("gdocout 9.9.9-rc1, 9.9.9rc1, 9.9.9.dev1 and 9.9.9+x: <…>\n".encode("utf-8"), "don't name 9.9.9"),
    ("v9.9.9.\n\n<…>\n".encode("utf-8"), "say nothing but"),
], ids=["no mark", "two marks", "three dots", "not UTF-8", "another version", "a pre-release", "nothing said"])
def test_release_notes_that_cant_be_filled_in_stop_it(release: Release, notes: bytes, says: str):
    release.notes.write_bytes(notes)
    release.refused(says)


def test_the_notes_are_utf_8_whatever_the_locale(release: Release):
    """The fake python3 also keeps Python from switching to UTF-8 by itself. The scan stops it, once it has the notes."""
    release.refused("the release scan stopped the release", LC_ALL="C", LANG="C", SCAN_EXIT="1")
    notes = Path(f"{release.log}.scanned").read_bytes().decode("utf-8")
    assert notes == NOTES.replace("<…>", SHA)


@pytest.mark.parametrize("args, env, says", [
    ((), {}, "usage: "), (("9.9.9",), {}, "usage: "), (("9.9.9", "NOTES", "more"), {}, "usage: "),
    (("v9.9.9", "NOTES"), {}, "not a version"), (("9.9.9", "nowhere.md"), {}, "no release notes at "),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": ""}, "RELEASE_SCAN is unset or empty"),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": "no-such-command"}, "command isn't found"),
    (("9.9.9", "NOTES"), {"RELEASE_SCAN": "scan\nscan"}, "more than one line"),
], ids=["nothing", "no notes", "too much", "v9.9.9", "notes missing", "no scan", "scan not found", "scan on two lines"])
def test_a_wrong_command_line_runs_nothing(release: Release, args: tuple, env: dict, says: str):
    r = release.run(*[str(release.notes) if a == "NOTES" else a for a in args], **env)
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert release.steps() == []


@pytest.mark.parametrize("tag, says", [
    (("-a", "v9.9.9", "-m", "gdocout 9.9.9", "HEAD~1"), "it is never replaced"), (("v9.9.9",), "it is never replaced"),
    (("-a", "v9.9.9", "-m", "some private words"), "with another message than 'gdocout 9.9.9'"),
    (("-a", "v9.9.9", "-m", "gdocout 9.9.9", "-m", "some private words"), "with another message"),
], ids=["another commit", "lightweight", "another message", "more message"])
def test_a_tag_that_isnt_this_releases_is_never_pushed(release: Release, tag: tuple, says: str):
    release.git("tag", *tag)
    r = release.release()
    assert r.returncode != 0 and says in r.stdout, r.stdout
    assert list(release.on_github()) == ["refs/heads/main"]


def test_a_tag_of_another_tag_is_never_pushed(release: Release):
    """The inner tag's own message would be published with it."""
    release.git("tag", "-a", "inner", "-m", "some private words")
    release.git("tag", "-a", "v9.9.9", "-m", "gdocout 9.9.9", "inner")
    r = release.release()
    assert r.returncode != 0 and "it is never replaced" in r.stdout, r.stdout
    assert list(release.on_github()) == ["refs/heads/main"]


def test_a_tag_by_someone_else_is_never_pushed(release: Release):
    release.git("tag", "-a", "v9.9.9", "-m", "gdocout 9.9.9", GIT_COMMITTER_NAME="Someone")
    r = release.release()
    assert r.returncode != 0 and "the tag v9.9.9 must be by RazorII" in r.stdout, r.stdout
    assert list(release.on_github()) == ["refs/heads/main"]


def test_a_refused_tag_keeps_main_back_and_the_next_run_finishes(release: Release):
    before, hook = release.on_github(), release.github / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1 ;; esac\n', encoding="utf-8")
    hook.chmod(0o755)
    r = release.release()
    assert r.returncode != 0 and release.on_github() == before, r.stdout
    tag = release.git("rev-parse", "refs/tags/v9.9.9")
    hook.unlink()
    r = release.release()
    assert r.returncode == 0, r.stdout
    assert release.on_github()["refs/tags/v9.9.9"] == tag, "the same tag, not a new one"


# From here on the push is done; the runs go on from there.

def test_a_draft_made_earlier_or_by_hand_gets_this_title_and_these_notes(pushed: Release):
    pushed.set(releases=[draft(name="junk", prerelease=True)])
    r = pushed.release()
    assert r.returncode == 0, r.stdout
    rel, = pushed.state()["releases"]
    assert rel["name"] == "gdocout 9.9.9" and rel["prerelease"] is False and rel["draft"] is False
    assert rel["notes"].startswith("Größer") and [a["name"] for a in rel["assets"]] == [WHEEL]


def test_a_published_release_is_only_checked_and_the_notes_are_said_to_be_unused(pushed: Release, after: tuple):
    pushed.set(releases=Release(after[0]).state()["releases"])
    pushed.notes.write_text("9.9.9 in other words: <…>\n", encoding="utf-8")
    r = pushed.release()
    assert r.returncode == 0 and f"{pushed.notes} was NOT applied" in r.stdout, r.stdout
    assert not [s for s in pushed.steps() if s.startswith("gh release")], "nothing left to do"


GOOD, BAD = {"name": WHEEL, "digest": f"sha256:{SHA}"}, {"name": WHEEL, "digest": "sha256:" + "0" * 64}
OTHER = {"name": "another.whl", "digest": f"sha256:{SHA}"}
RELEASES = {
    "a draft with another wheel": ([draft(assets=[BAD])], {}, f"holds something other than {WHEEL}"),
    "a draft with a foreign asset": ([draft(assets=[GOOD, OTHER])], {}, "another.whl is attached"),
    "an upload that arrives as something else": ([], dict(arrives="0" * 64), f"{WHEEL} has digest sha256:000"),
    "two drafts": ([draft(), draft(id=8)], {}, "GitHub has 2 releases for v9.9.9"),
    "published, not immutable": ([draft(draft=False, immutable=False, assets=[GOOD])], {}, "it isn't immutable"),
    "published with another wheel": ([draft(draft=False, immutable=True, assets=[BAD])], {}, f"{WHEEL} has digest sha256:000"),
    "publishing doesn't make it immutable": ([], dict(publishes=False), "it isn't immutable"),
    "no digest after ten looks": ([], dict(looks=99), "hasn't given"),
}


@pytest.mark.parametrize("found", RELEASES)
def test_a_release_on_github_that_isnt_right_stops_it(pushed: Release, found: str):
    releases, hub, says = RELEASES[found]
    pushed.set(releases=releases, **hub)
    r = pushed.release()
    assert r.returncode != 0 and says in r.stdout and "is published as an immutable release" not in r.stdout, r.stdout
    if found != "publishing doesn't make it immutable":
        assert "gh release edit v9.9.9" not in pushed.steps(), "it was published"


def test_a_digest_that_comes_late_is_waited_for(pushed: Release):
    pushed.set(looks=3)
    r = pushed.release()
    assert r.returncode == 0 and pushed.steps().count("sleep") == 2, r.stdout


def test_a_rerun_after_the_push_waits_for_the_run_that_push_started(pushed: Release):
    pushed.set(runs=[ran("test"), ran("test", id=2, status="in_progress", conclusion=None)])
    r = pushed.release()
    assert r.returncode != 0 and "test.yml is still running on" in r.stdout, r.stdout

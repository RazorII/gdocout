"""scripts/release.sh, the file every plugin shares, and what it takes from scripts/release_plugin.sh.

THIS TEST IS THE SAME IN EVERY PLUGIN THAT HAS IT, as release.sh is: change the shared copies and copy both. The release
of a made-up plugin runs here in a throwaway repo, with a local bare repo as GitHub's git side. Real: git, bash and the
script's own Python helper. Fake: pytest and the tools it calls through ``$PYTHON``, ``gh`` and the release scan.
What a plugin has of its own (its settings, its gates) is tested in its other release tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
MASTER_SHA256 = "d1807f126edc8260130d321a69f604bcc0fa0b284ee219edfd0aa8079a6131a1"
NOREPLY = "1577315+RazorII@users.noreply.github.com"
ORIGIN = "https://github.com/RazorII/example.git"
WHEEL = "example-9.9.9-py3-none-any.whl"
SHA = hashlib.sha256(b"a wheel").hexdigest()
BASH = "/bin/bash" if Path("/bin/bash").exists() else "bash"          # the release Mac's is 3.2
posix = pytest.mark.skipif(sys.platform == "win32", reason="not on this system: release.sh is bash")

SETTINGS = {"plugin": "example", "repo_tests": "(tests/test_docs.py)", "strict_env": "(EXAMPLE_STRICT=1)",
            "allowed_skip": '"not here"', "bench_history": "yes", "github_ci": "yes", "github_wheel": "yes", "notes_file": "yes"}
GATES = ("gate_environment", "gate_before_tests", "gate_after_tests", "after_publish")

# In front of every fake: log the call, and when it matches the pattern $WHEN for the first time, run $DO.
MOMENT = r"""#!/bin/sh
name=${0##*/}
[ "$name" = git ] || printf '%s\n' "$name $*" >> "$LOG"
case "$name $*" in $WHEN) if [ ! -e "$LOG.done" ]; then : > "$LOG.done"; PATH=$REAL_PATH; eval "$DO"; fi ;; esac
"""
FAKE_GIT = MOMENT + r"""
case "$*" in
  "remote get-url --push --all origin") [ -z "$PUSH_URL" ] || { echo "$PUSH_URL"; exit; } ;;
  "remote get-url origin") [ -z "$FETCH_URL" ] || { echo "$FETCH_URL"; exit; } ;;
  "tag -a "*) printf '%s\n' "git $*" >> "$LOG" ;;
  *" push "*|"push "*) printf '%s\n' "git $*" >> "$LOG"
    # Nothing is pushed in a test, not even to a folder: the made-up GitHub takes what the last two words offer.
    while [ $# -gt 2 ]; do shift; done
    PATH=$REAL_PATH; case $1 in *:*) ;; *) set -- "$1:$1" "$2" ;; esac
    exec git -C ../github.git fetch -q --no-tags "$PWD" "$1" "$2:$2" ;;
esac
PATH=$REAL_PATH
exec git "$@"
"""
# "$PYTHON": the script's own code runs for real, on this checkout's package; everything else is only written down.
FAKE_PYTHON = r"""
import os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
caller = sorted(k for k in os.environ if k.startswith(("PYTHON", "PYTEST")) and k not in ("PYTHON", "PYTHONDONTWRITEBYTECODE"))
with open(os.environ["LOG"], "a", encoding="utf-8") as log:
    log.write(f"  strict={os.environ.get('EXAMPLE_STRICT')} caller={caller}\n")
if args[0] == "-" or args[0].endswith("helper.py"):
    env = dict(os.environ, PYTHONPATH=os.environ.get("INSTALLED", "src"))
    sys.exit(subprocess.run([sys.executable, *args], env=env).returncode)
if "--junitxml" in args:
    Path(args[args.index("--junitxml") + 1]).write_text(os.environ["REPORT"], encoding="utf-8")
if args[0].endswith("build_wheel.py"):
    out = Path(args[args.index("--out") + 1])
    out.mkdir()
    (out / "example-9.9.9-py3-none-any.whl").write_bytes(os.environ.get(f"BUILDS_{out.name.upper()}", "a wheel").encode())
"""
# gh, with GitHub's side of the release in a JSON file.
FAKE_GH = r"""
import hashlib, json, os, re, sys
from pathlib import Path
args = sys.argv[1:]
file = Path(os.environ["GITHUB"])
hub = json.loads(file.read_text(encoding="utf-8"))
if args[0] == "api":
    what = args[1][len("repos/RazorII/example/"):]
    sha = (re.findall(r"[0-9a-f]{40}", what) or [""])[0]
    if what == "immutable-releases":
        answer = {"enabled": hub["immutable"]}
    elif what.startswith("actions/workflows/test.yml/runs?head_sha="):
        answer = {"workflow_runs": [dict(r, head_sha=sha) for r in hub["runs"]]}
    elif what.startswith("commits/"):
        answer = {"total_count": hub["total"] or len(hub["checks"]), "check_runs": [dict(r, head_sha=sha) for r in hub["checks"]]}
    elif what.startswith("check-runs/"):
        said = hub["said"][what.split("/")[1]].replace("HEAD", hub["checked"])
        answer = [{"title": "wheel", "message": said}] if said else []
    elif what.startswith("releases?"):
        answer = hub["releases"]
    else:
        answer = hub["releases"][0]
    if sha:
        hub["checked"] = sha
        file.write_text(json.dumps(hub), encoding="utf-8")
    print(json.dumps(answer))
    sys.exit()
if args[1] == "create":
    hub["releases"].append({"id": 7, "tag_name": args[2], "draft": True, "prerelease": False, "assets": []})
rel = hub["releases"][0]
for flag, key in (("--title", "name"), ("--notes", "notes"), ("--notes-file", "notes")):
    if flag in args:
        rel[key] = args[args.index(flag) + 1]
        if flag == "--notes-file":
            rel[key] = Path(rel[key]).read_text(encoding="utf-8")
if args[1] == "upload":
    wheel = Path(args[3])
    digest = "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()
    rel["assets"].append({"name": wheel.name, "digest": digest if hub["digests"] else None})
if args[1] == "edit":
    rel.update(draft="--draft=false" not in args, immutable=hub["keeps"])
    if "--prerelease=false" in args:
        rel["prerelease"] = False
file.write_text(json.dumps(hub), encoding="utf-8")
"""


def ran(name: str, id: int, status: str = "completed", conclusion: "str | None" = "success") -> dict:
    return {"id": id, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": "github-actions"}}


GREEN = dict(immutable=True, runs=[ran("test", 3)], checks=[ran("wheel", 2), ran("ci-ok", 1)], total=0, checked="",
             said={"1": f"commit HEAD builds {WHEEL} sha256:{SHA}"}, releases=[], digests=True, keeps=True)


def report(tests: int = 9, skips: "tuple[str, ...]" = (), **counts: int) -> str:
    said = " ".join(f'{k}="{v}"' for k, v in {"tests": tests, "skipped": len(skips), "failures": 0, "errors": 0, **counts}.items())
    return f"<testsuites><testsuite {said}>" + "".join(f'<testcase><skipped message="{s}"/></testcase>' for s in skips) + "</testsuite></testsuites>"


def plugin_file(change: "dict[str, str | None] | None" = None, more: str = "") -> str:
    """A release_plugin.sh for the made-up plugin. ``change``: another value or gate body, or None to leave it out."""
    all_ = {**SETTINGS, **{g: f'echo "{g} strict=$(strict env | grep -c EXAMPLE_STRICT=1)" >> "$LOG"' for g in GATES}, **(change or {})}
    return "\n".join(f"{k}() {{\n{v}\n}}" if k in GATES else f"{k}={v}" for k, v in all_.items() if v is not None) + "\n" + more


class Release:
    def __init__(self, tmp: Path) -> None:
        self.repo, self.github, self.log, self.hub = tmp / "repo", tmp / "github.git", tmp / "log.txt", tmp / "github.json"
        self.notes, bin_ = tmp / "notes.md", tmp / "bin"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON", "PYTEST", "EXAMPLE_"))}
        self.env.update(PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}", REAL_PATH=os.environ["PATH"], LOG=str(self.log),
                        GITHUB=str(self.hub), RELEASE_SCAN="scan --strict", PYTHON=str(bin_ / "python3"), WHEN="", DO="",
                        FETCH_URL=ORIGIN, PUSH_URL=ORIGIN, REPORT=report())

    def prepare(self) -> None:
        """Once for all tests; each one gets a copy."""
        bin_ = self.repo.parent / "bin"
        for d in (bin_, *(self.repo / d for d in ("src/example", "scripts", "tests"))):
            d.mkdir(parents=True)
        for name, code in (("python3", FAKE_PYTHON), ("gh", FAKE_GH)):
            (bin_ / f"{name}.py").write_text(code, encoding="utf-8")
            (bin_ / name).write_text(f"{MOMENT}exec '{sys.executable}' -S -B \"$0.py\" \"$@\"\n", encoding="utf-8")
        for name, code in (("git", FAKE_GIT), ("scan", MOMENT), ("sleep", "#!/bin/sh\n")):
            (bin_ / name).write_text(code, encoding="utf-8")
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.git("init", "-q", "-b", "main")
        for key, value in (("user.name", "RazorII"), ("user.email", NOREPLY), ("commit.gpgsign", "false"), ("tag.gpgsign", "false"),
                           ("gc.auto", "0"), ("maintenance.auto", "false")):
            self.git("config", key, value)
        shutil.copy(SCRIPTS / "release.sh", self.repo / "scripts/release.sh")
        (self.repo / "src/example/__init__.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
        (self.repo / "tests/test_docs.py").write_text("EXAMPLE_STRICT\n", encoding="utf-8")
        self.settings()
        self.git("clone", "-q", "--bare", ".", "../github.git")
        self.git("remote", "add", "origin", "../github.git")
        self.git("commit", "-q", "--allow-empty", "-m", "9.9.9")
        self.notes.write_text("9.9.9 is here: `<…>`\n", encoding="utf-8")
        self.hub.write_text(json.dumps(GREEN), encoding="utf-8")

    def settings(self, change: "dict[str, str | None] | None" = None, more: str = "") -> None:
        (self.repo / "scripts/release_plugin.sh").write_text(plugin_file(change, more), encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "settings")

    def git(self, *args: str, **env: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, stdout=subprocess.PIPE,
                              env={**self.env, "PATH": self.env["REAL_PATH"], **env}, encoding="utf-8").stdout.strip()

    def to_github(self, *refs: str) -> None:
        """Somebody else put this there."""
        self.git("-C", str(self.github), "fetch", "-q", "--no-tags", str(self.repo), *refs)

    def set(self, **what: object) -> None:
        self.hub.write_text(json.dumps({**self.state(), **what}), encoding="utf-8")

    def state(self) -> dict:
        return json.loads(self.hub.read_text(encoding="utf-8"))

    def run(self, *args: str, script: str = "scripts/release.sh", **env: str) -> "subprocess.CompletedProcess[str]":
        self.log.write_text("", encoding="utf-8")
        return subprocess.run([BASH, script, *(args or ("9.9.9", str(self.notes)))], cwd=str(self.repo), env={**self.env, **env},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")

    def done(self, *args: str, **env: str) -> str:
        r = self.run(*args, **env)
        assert r.returncode == 0 and "is published as an immutable release" in r.stdout, r.stdout
        return r.stdout

    def refused(self, says: str, *args: str, **env: str) -> str:
        """It stops, says so, and nothing is tagged, pushed or released."""
        r = self.run(*args, **env)
        assert r.returncode != 0 and says in r.stdout, r.stdout
        assert self.git("tag", "--list") == "" and "v9.9.9" not in self.on_github() and self.state()["releases"] == []
        return r.stdout

    def steps(self) -> "list[str]":
        return [ln for ln in self.log.read_text(encoding="utf-8").splitlines() if not ln.startswith("  ")]

    def on_github(self) -> str:
        return self.git("ls-remote", str(self.github))


@pytest.fixture(scope="module")
def ready(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("ready")
    Release(tmp).prepare()
    return tmp


@pytest.fixture
def release(ready: Path, tmp_path: Path) -> Release:
    shutil.copytree(ready, tmp_path / "x")
    return Release(tmp_path / "x")


def test_release_sh_is_the_shared_copy():
    """A change made here alone would be lost with the next copy, and the other plugins would never get it."""
    text = (SCRIPTS / "release.sh").read_text(encoding="utf-8")
    assert re.findall(r"^shared_version=(\d+)$", text, re.M), "it names its version"
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == MASTER_SHA256, (
        "scripts/release.sh was changed in this repo: change the shared copy, and copy it and this test to every plugin")


@posix
def test_a_release_runs_every_gate_once_and_in_order(release: Release):
    said = release.done()
    head = release.git("rev-parse", "HEAD")
    api, build = "gh api repos/RazorII/example/", f"python3 tools/build_wheel.py --commit {head} --out "
    order = ["python3 - example", "gate_environment", "python3 -m pytest -q -p no:cacheprovider tests/test_release.py",
             "python3 scripts/bench_history.py check --version 9.9.9", "python3 scripts/bench_history.py render --check",
             "gate_before_tests", "python3 -m pytest -q -p no:cacheprovider -rs --junitxml ", "no-skips", "gate_after_tests",
             f"{api}immutable-releases", "immutable", f"{api}actions/workflows/test.yml/runs?head_sha={head}&", "ci-done",
             f"{api}commits/{head}/check-runs?per_page=100", "ci-green", build, build, "wheel", "wheel",
             f"{api}check-runs/1/annotations?per_page=100", "same-wheel", "notes", "scan --strict ",
             f"git tag -a v9.9.9 -m example 9.9.9 {head}",
             f"git -c push.followTags=false push --atomic origin {head}:refs/heads/main refs/tags/v9.9.9",
             f"{api}releases?", "state", "gh release create v9.9.9 ", f"{api}releases?", "state", "gh release upload v9.9.9 ",
             f"{api}releases/7", "check", "gh release edit v9.9.9 ", f"{api}releases/7", "check", "after_publish"]
    steps = [re.sub(r"^python3 \S+/helper\.py ", "", s) for s in release.steps()]
    assert [s[:len(o)] for s, o in zip(steps, order)] == order and len(steps) == len(order), "\n".join(steps)
    scan, = [s for s in steps if s.startswith("scan ")]
    assert re.fullmatch(rf"scan --strict \S+/{re.escape(WHEEL)} \S+/release-notes\.md", scan), "both files that are published"
    assert f"{head}\trefs/heads/main" in release.on_github()
    rel, = release.state()["releases"]
    assert rel["name"] == "example 9.9.9" and rel["notes"] == f"9.9.9 is here: `{SHA}`\n" and rel["draft"] is False
    assert "bench_history=yes github_ci=yes github_wheel=yes notes_file=yes" in said, "what is off is said"


@posix
def test_only_the_repo_level_tests_and_what_a_gate_asks_for_run_strict(release: Release):
    """And nothing of the caller's Python or pytest settings, or of his strict mode, reaches any of them."""
    release.done(PYTHONPATH="/x", PYTHONOPTIMIZE="1", PYTEST_ADDOPTS="-k nothing", PYTEST_PLUGINS="x", VIRTUAL_ENV="/x", EXAMPLE_STRICT="0")
    log = release.log.read_text(encoding="utf-8").splitlines()
    seen = {a.split("/")[-1][:60]: b for a, b in zip(log, log[1:]) if a.startswith("python3 ")}
    assert {b for b in seen.values()} == {"  strict=None caller=[]", "  strict=1 caller=[]"}, seen
    assert [a for a, b in zip(log, log[1:]) if "strict=1 " in b and a.startswith("python3 ")] == [a for a in log if "--junitxml" in a]
    assert all(f"{g} strict=1" in log for g in GATES), "strict works in a gate"


@posix
def test_with_every_option_off_nothing_of_them_runs_and_a_draft_keeps_its_notes(release: Release):
    release.settings(dict(bench_history="no", github_ci="no", github_wheel="no", notes_file="no", strict_env="()", allowed_skip='""',
                          **{g: "nothing" for g in GATES}))
    release.set(releases=[{"id": 7, "tag_name": "v9.9.9", "draft": True, "prerelease": True, "name": "junk", "notes": "by hand", "assets": []}])
    said = release.done("9.9.9")
    assert "bench_history=no github_ci=no github_wheel=no notes_file=no" in said
    assert not [s for s in release.steps() if re.search(r"bench_history|check-runs|test\.yml|annotations|helper\.py notes", s)]
    rel, = release.state()["releases"]
    assert (rel["name"], rel["prerelease"], rel["notes"], rel["draft"]) == ("example 9.9.9", False, "by hand", False)


@posix
def test_a_draft_from_an_earlier_run_gets_the_notes_handed_over_now(release: Release):
    release.set(releases=[{"id": 7, "tag_name": "v9.9.9", "draft": True, "prerelease": True, "name": "junk", "notes": "old", "assets": []}])
    release.done()
    rel, = release.state()["releases"]
    assert (rel["name"], rel["prerelease"], rel["notes"], rel["draft"]) == ("example 9.9.9", False, f"9.9.9 is here: `{SHA}`\n", False)


# --- release_plugin.sh: a mistake in it never leaves a gate out

@posix
@pytest.mark.parametrize("name", [*SETTINGS, *GATES])
def test_a_missing_setting_or_gate_stops_before_anything_runs(release: Release, name: str):
    release.settings({name: None})
    # The caller's environment doesn't fill the gap, not even with a function.
    says = f"release_plugin.sh doesn't {'define' if name in GATES else 'set'} {name}"
    release.refused(says, **{name: "yes", f"BASH_FUNC_{name}%%": "() { :; }", f"BASH_FUNC_{name}()": "() { :; }"})
    assert release.steps() == []


WRONG = {
    "a misspelled setting": ({}, "github_cl=yes", "release_plugin.sh sets github_cl, which release.sh doesn't know"),
    "a misspelled gate": ({}, "gate_after_test() { false; }", "release_plugin.sh defines gate_after_test, which release.sh never calls"),
    "yess": ({"github_ci": "yess"}, "", "must set github_ci to yes or no, not to 'yess'"),
    "nothing after the =": ({"bench_history": ""}, "", "must set bench_history to yes or no, not to ''"),
    "no plugin name": ({"plugin": ""}, "", "sets plugin to '', which isn't a name"),
    "one word for a list": ({"repo_tests": "tests/test_docs.py"}, "", "must set repo_tests as a list"),
    "a list for one word": ({"allowed_skip": "(not here)"}, "", "must set allowed_skip as one word"),
    "no tests": ({"repo_tests": "()"}, "", "names no repo_tests"),
    "a strict mode that is off": ({"strict_env": "(EXAMPLE_STRICT=0)"}, "", "strict_env holds NAME=1 only, not 'EXAMPLE_STRICT=0'"),
    "a strict mode no test reads": ({"strict_env": "(EXAMPLE_STRCT=1)"}, "", "strict_env sets EXAMPLE_STRCT, which nothing in tests/ reads"),
    "GitHub's wheel without its CI": ({"github_ci": "no"}, "", "github_wheel=yes needs github_ci=yes"),
    "a syntax error": ({}, "if then", "syntax error"),
    "a command that fails": ({}, "false", ""),
    "an exit": ({}, "exit 0", "release.sh ended before its last line"),
    "another stop": ({}, "stop() { :; }", "readonly function"),
}


@posix
@pytest.mark.parametrize("mistake", WRONG)
def test_a_mistake_in_the_plugins_file_stops_before_anything_runs(release: Release, mistake: str):
    change, more, says = WRONG[mistake]
    release.settings(change, more)
    release.refused(says)
    assert release.steps() == []


@posix
def test_a_missing_plugin_file_and_another_checkouts_script_stop_it(release: Release):
    shutil.copytree(release.repo / "scripts", release.repo.parent / "scripts")
    release.refused("run that one's own scripts/release.sh", script="../scripts/release.sh")
    (release.repo.parent / "scripts/release_plugin.sh").unlink()
    release.refused("release_plugin.sh is missing", script="../scripts/release.sh")
    assert release.steps() == []


@posix
def test_an_option_that_is_off_although_the_repo_has_the_check_stops_it(release: Release):
    (release.repo / "scripts/bench_history.py").write_text("", encoding="utf-8")
    release.settings({"bench_history": "no"})
    release.refused("bench_history=no, and this repo has scripts/bench_history.py")
    (release.repo / ".github/workflows").mkdir(parents=True)
    (release.repo / ".github/workflows/test.yml").write_text('echo "::notice title=wheel::$BUILT"\n', encoding="utf-8")
    release.settings({"github_wheel": "no"})
    release.refused("github_wheel=no, and this repo's test.yml says which wheel GitHub built")
    assert release.steps() == []


@posix
@pytest.mark.parametrize("gate", GATES[:3])
@pytest.mark.parametrize("body", ["false\necho went on", "stop 'made up'", "( exit 3 )\n:", "exit 0"], ids=["fails", "stops", "a subshell", "exit 0"])
def test_a_gate_that_fails_stops_the_release_there(release: Release, gate: str, body: str):
    release.settings({gate: body})
    said = release.refused(f"{gate} in scripts/release_plugin.sh stopped the release")
    assert "went on" not in said and not [s for s in release.steps() if s.startswith(("scan ", "python3 tools/build"))]


@posix
def test_a_gate_that_switches_set_e_off_does_so_for_itself_only(release: Release):
    release.settings({"gate_environment": "set +e"})
    release.refused("", WHEN="python3 -m pytest*tests/test_release.py", DO="exit 1")
    assert release.steps()[-1].endswith("tests/test_release.py")


# --- the protections every plugin gets

COMMIT = "git commit -q --allow-empty -m 'not checked by anyone'"


@posix
@pytest.mark.parametrize("when, do, says", [
    ("python3 -m pytest*tests/test_release.py", COMMIT, "by the time the wheel was built"),
    ("scan *", COMMIT, "right before the tag"), ("scan *", "git checkout -q -b other", "now it's other at"),
    ("scan *", "echo x > left.txt", "with uncommitted changes"),
], ids=["a commit during the first tests", "a commit during the scan", "another branch", "a new file"])
def test_a_checkout_that_changes_meanwhile_stops_it(release: Release, when: str, do: str, says: str):
    release.git("config", "status.showUntrackedFiles", "no")
    assert says in release.refused("this checkout changed while the release ran", WHEN=when, DO=do)


@posix
def test_a_git_status_that_fails_right_before_the_tag_stops_it(release: Release):
    release.refused("git status failed, so nobody knows whether the tree is clean", WHEN="scan *", DO="echo junk > .git/index")


@posix
def test_a_commit_made_with_the_tag_is_neither_tagged_nor_pushed(release: Release):
    checked = release.git("rev-parse", "HEAD")
    release.done(WHEN="git tag -a*", DO=COMMIT)
    assert release.git("rev-parse", "HEAD") != checked == release.git("rev-parse", "v9.9.9^{commit}")
    assert f"{checked}\trefs/heads/main" in release.on_github()


@posix
@pytest.mark.parametrize("when, says", [
    ("git rev-parse --verify*", "couldn't read which commit HEAD is"), ("git status*", "git status failed"), ("git log*", "git log failed"),
    ("git ls-remote --exit-code --heads*", "couldn't ask GitHub for its main branch (git ls-remote exit 128): fatal: made up"),
    ("git fetch*", "fatal: made up"), ("git remote get-url origin", "fatal: made up"), ("git remote get-url --push*", "fatal: made up")])
def test_a_git_that_fails_stops_it(release: Release, when: str, says: str):
    release.refused(says, WHEN=when, DO="echo 'fatal: made up' >&2; exit 128")


@posix
@pytest.mark.parametrize("urls", [dict(FETCH_URL="https://github.com/RazorII/another.git"), dict(PUSH_URL="../github.git"),
                                  dict(PUSH_URL=f"{ORIGIN}\n../github.git")], ids=["fetch", "push", "two"])
def test_an_origin_that_isnt_the_plugins_repo_on_github_stops_it(release: Release, urls: dict):
    release.refused("origin must be GitHub's RazorII/example", **urls)


@posix
def test_a_main_on_github_that_this_checkout_lacks_stops_it(release: Release):
    release.git("commit", "-q", "--allow-empty", "-m", "merged there")
    release.to_github("HEAD:refs/heads/main")
    release.git("reset", "-q", "--hard", "HEAD~1")
    release.refused("GitHub's main has commits this checkout lacks")


@posix
def test_the_state_of_the_checkout_stops_it(release: Release):
    release.git("config", "status.showUntrackedFiles", "no")
    (release.repo / "left.txt").write_text("x", encoding="utf-8")
    release.refused("commit everything first")
    (release.repo / "left.txt").unlink()
    release.git("checkout", "-q", "-b", "other")
    release.refused("release from main: this checkout is on other")
    release.git("checkout", "-q", "main")
    release.git("config", "user.email", "x@example.org")           # the tag would carry it
    release.refused("commits and the tag must be by RazorII")
    release.git("config", "user.email", NOREPLY)
    release.git("commit", "-q", "--allow-empty", "-m", "x", GIT_AUTHOR_EMAIL="x@example.org")
    release.refused("commits and the tag must be by RazorII")
    release.git("commit", "-q", "--allow-empty", "-m", "a good one on top")
    release.refused("commits and the tag must be by RazorII")


@posix
def test_a_python_with_another_checkouts_package_stops_it(release: Release):
    other = release.repo.parent / "other"
    shutil.copytree(release.repo / "src", other)
    release.refused("not from this checkout", INSTALLED=str(other))
    release.refused("can't import example", INSTALLED="/nowhere")
    assert release.steps() == ["python3 - example"], "nothing else has run"


@posix
def test_two_builds_that_differ_stop_it(release: Release):
    release.refused("the wheel built twice from one commit gave two files", BUILDS_AGAIN="another")
    release.refused("GitHub's Mac built another wheel", BUILDS_DIST="another", BUILDS_AGAIN="another")


@posix
@pytest.mark.parametrize("says, about", [
    ("must all run and pass: 0 tests", dict(REPORT=report(0))), ("1 failed", dict(REPORT=report(failures=1))),
    ("1 skipped", dict(REPORT=report(9, ("no such program", "not here: a Mac"))),),
    ("2 tests, 0 skipped", dict(REPORT=report(2, ("not here", "not here"))))], ids=["none", "failed", "skipped", "all skipped"])
def test_the_repo_level_tests_must_all_run_and_pass(release: Release, says: str, about: dict):
    release.refused(says, **about)


@posix
def test_the_one_allowed_reason_to_skip_is_let_through(release: Release):
    release.done(REPORT=report(9, ("Skipped: not here: another system", "not here")))


HUB = {
    "immutable releases off": (dict(immutable=False), "immutable releases are off"),
    "a run still going": (dict(runs=[ran("test", 3), ran("test", 4, "queued", None)]), "test.yml is still running"),
    "never run": (dict(runs=[]), "test.yml hasn't run on"),
    "one red ci-ok of two": (dict(checks=[ran("wheel", 2), ran("ci-ok", 1), ran("ci-ok", 4, conclusion="failure")]), "ci-ok on"),
    "a red test job": (dict(checks=[ran("wheel", 2), ran("ci-ok", 1), ran("test (x)", 4, conclusion="failure")]), "test (x) on"),
    "no ci-ok": (dict(checks=[ran("wheel", 2)]), "no ci-ok check run"),
    "a cut-off list": (dict(total=101), "listed only 2"),
    "another wheel": (dict(said={"1": f"{'0' * 64}  {WHEEL}"}), "GitHub's Mac built another wheel"),
    "a merge's wheel only": (dict(said={"1": f"commit 0ther builds {WHEEL} sha256:{SHA}"}), "names no wheel built from"),
    "no wheel named": (dict(said={"1": ""}), "has 0 annotations titled wheel"),
}


@posix
@pytest.mark.parametrize("answer", HUB)
def test_githubs_answers_stop_it_before_the_tag(release: Release, answer: str):
    hub, says = HUB[answer]
    release.set(**hub)
    release.refused(says)


@posix
def test_a_scan_that_finds_something_stops_it(release: Release):
    release.refused("the release scan stopped the release", WHEN="scan *", DO="exit 1")


@posix
def test_a_draft_without_a_digest_isnt_published_and_a_release_that_can_change_is_reported(release: Release):
    release.set(digests=False)
    r = release.run()
    assert r.returncode != 0 and "hasn't given" in r.stdout and release.state()["releases"][0]["draft"] is True, r.stdout
    release.set(releases=[], digests=True, keeps=False)
    r = release.run()
    assert r.returncode != 0 and "it isn't immutable" in r.stdout and "is published as" not in r.stdout, r.stdout


@posix
def test_the_other_way_to_name_githubs_wheel_counts_too(release: Release):
    release.set(said={"1": f"{SHA}  {WHEEL}"})
    release.done()


@posix
@pytest.mark.parametrize("tag, says", [
    (("v9.9.9",), "it is never replaced"), (("-a", "v9.9.9", "-m", "example 9.9.9", "HEAD~1"), "it is never replaced"),
    (("-a", "v9.9.9", "-m", "example 9.9.9", "inner"), "it is never replaced"),
    (("-a", "v9.9.9", "-m", "example 9.9.9", "-m", "private words"), "with another message than 'example 9.9.9'")],
    ids=["lightweight", "another commit", "a tag of a tag", "another message"])
def test_a_tag_that_isnt_this_releases_is_never_pushed(release: Release, tag: tuple, says: str):
    release.git("tag", "-a", "inner", "-m", "private words")
    release.git("tag", *tag)
    r = release.run()
    assert r.returncode != 0 and says in r.stdout and "tag" not in release.on_github(), r.stdout


@posix
def test_a_tag_by_someone_else_is_never_pushed(release: Release):
    r = release.run(GIT_COMMITTER_NAME="Someone")
    assert r.returncode != 0 and f"the tag v9.9.9 must be by RazorII <{NOREPLY}>; it is by Someone" in r.stdout, r.stdout
    assert "tag" not in release.on_github()


@posix
def test_another_tag_of_that_name_on_github_stops_before_the_release(release: Release):
    """The push says it's fine (a tag made there meanwhile, a remote that lies); what GitHub has is another tag."""
    release.git("tag", "-a", "v9.9.9", "-m", "another", "HEAD~1")
    release.to_github("refs/tags/v9.9.9:refs/tags/v9.9.9")
    release.git("tag", "-d", "v9.9.9")
    r = release.run(WHEN="git *push --atomic*", DO="exit 0")
    assert r.returncode != 0 and "v9.9.9 did not reach GitHub; it answers: " in r.stdout, r.stdout
    assert release.state()["releases"] == []


@posix
@pytest.mark.parametrize("args, says", [(("9.9.9",), "usage: "), (("9.9.9", "NOTES", "more"), "usage: "), (("v9.9.9", "NOTES"), "not a version"),
                                        (("9.9.8", "NOTES"), "is not at 9.9.8"), (("9.9.9", "none.md"), "no release notes at ")])
def test_a_wrong_command_line_runs_nothing(release: Release, args: tuple, says: str):
    release.refused(says, *[str(release.notes) if a == "NOTES" else a for a in args])
    assert release.steps() == []


@posix
def test_notes_where_the_plugin_takes_none_stop_it(release: Release):
    release.settings({"notes_file": "no"})
    release.refused("usage: ", "9.9.9", str(release.notes))

#!/usr/bin/env bash
# Tag a release, push it, publish it as an immutable GitHub release with its wheel, and prove it.
#
# THIS FILE IS THE SAME IN EVERY PLUGIN THAT HAS IT. Don't change it in one of them: change the shared copy, raise
# shared_version, and copy it to all. What differs per plugin is in scripts/release_plugin.sh: its name, its test
# files, which of the optional checks it has, and its own gates. That file has to set every setting and define every
# function named below, and nothing else, so a misspelled or a missing one stops the script before anything runs.
#
# A release ships one asset, <plugin>-X.Y.Z-py3-none-any.whl, which installs come from. The build backend is pinned
# exactly, so one commit builds the same wheel byte for byte, and immutable releases lock it once it's published.
# GitHub's main moves only together with the tag, in one push, so main never names a release that isn't there.
# `git push --follow-tags` skips lightweight tags, so a tag can stay local without anyone noticing.
#
# Before anything is tagged this script refuses unless:
#   - scripts/release_plugin.sh is complete, the version is X.Y.Z, the release notes are a file (notes_file), and
#     RELEASE_SCAN names a command that is found (below). These are checked before anything else runs;
#   - this is the release.sh of the checkout it's started in, and src/<plugin>/__init__.py's __version__ line says
#     that version;
#   - PYTHON imports the plugin from this checkout, and the plugin's gate_environment passes. Python's and pytest's
#     own settings in the caller's environment (PYTHONPATH, PYTEST_ADDOPTS, ...) reach no gate;
#   - tests/test_release.py passes, the tree is clean (untracked files count), this checkout is on main, and origin is
#     the plugin's repo on GitHub. HEAD is read once, at the start: that commit is checked, asked about, built, tagged
#     and pushed, by its hash. If HEAD, the branch or the tree is something else after the build or right before the
#     tag, the script stops;
#   - every commit that isn't on GitHub's main yet, and the name and email git will put on the tag, are RazorII's,
#     with RazorII's GitHub noreply address as both author and committer email. What GitHub's main already has stays
#     as it is: a contributor's merged pull request keeps its own names. This checkout must contain GitHub's main;
#   - bench_history: docs/benchmarks/history.json has an entry for this version, and what is drawn from it is current;
#   - the plugin's gate_before_tests passes;
#   - Gate 1: repo_tests pass in strict mode with nothing skipped, except for the one reason in allowed_skip;
#   - Gate 2: the plugin's gate_after_tests passes;
#   - Gate 3: GitHub's immutable releases are on for the repo, so a published release, its tag and its wheel can
#     never change;
#   - Gate 4, github_ci: GitHub Actions has run test.yml on exactly this commit, no such run is still going, and every
#     ci-ok, wheel and test check run of it there concluded success. The commit isn't on main yet: push it to a branch
#     first, and CI runs on it there. This script's own push starts CI once more, on main, and the script doesn't wait
#     for it; a rerun after the push does;
#   - Gate 5: tools/build_wheel.py builds the wheel twice, each from its own clean export of the commit, under this
#     version's name, and both are one file. That file is the one uploaded;
#   - Gate 6, github_wheel: GitHub's Mac built the same wheel from this commit, as ci-ok's annotation says.
#     provenance.yml builds it there again after the release and could never attest another one;
#   - notes_file: the notes are UTF-8, name this version, say something, and hold one <…>, which the wheel's SHA-256
#     replaces;
#   - Gate 7: the release scan (RELEASE_SCAN) finds nothing in the wheel, nor in the filled-in notes.
# Then it makes the annotated tag (a rerun accepts this release's own: annotated, with its message, on this commit),
# checks the tagger like the commits, pushes the commit to main and the tag in one --atomic push that takes no other
# tag along, and checks that this very tag is on GitHub. Then, in GitHub's documented order for immutable releases: it
# creates the release as a draft, uploads the wheel, checks that the draft holds exactly that one asset at the built
# wheel's digest, publishes it under this title and not as a pre-release, and checks that the published release is
# immutable with the same digest. A rerun resumes: a draft without the wheel gets it, a draft with the wheel at that
# digest is published, and a published release is only checked. A draft holding anything else stops the release until
# that asset is deleted on GitHub. A published release is never edited to change what it ships: a mistake is fixed by
# the next patch version. Last, the plugin's after_publish says what is left to do.
#
# usage: RELEASE_SCAN='<command> [args...]' scripts/release.sh X.Y.Z [NOTES.md]
# NOTES.md: only and always where the plugin sets notes_file=yes. Keep the file outside the repo, or the tree isn't
# clean. A relative path is taken from where you start the script.
# Environment: PYTHON (default python3) has this checkout installed with its test extra (-e ".[test]"); uv is on PATH
# (or UV names it) for the build. RELEASE_SCAN is required: the maintainer's release scan, a command (split on
# whitespace, never globbed; one line) that is run with the built wheel, and the filled-in notes if there are any, as
# its last arguments (a relative command path is taken from where you start the script). A non-zero exit stops the
# release before anything is tagged.
set -euo pipefail
shared_version=1
stop() { echo "$1" >&2; exit 1; }

# An end that isn't this script's own is never a success: an `exit 0` in the plugin's file would look like one.
work=""; own_gate=""; finished=""
ended() {
  local rc=$?
  [ -z "$work" ] || rm -rf "$work"
  [ -z "$own_gate" ] || echo "$own_gate in scripts/release_plugin.sh stopped the release" >&2
  [ "$rc" -ne 0 ] || [ -n "$finished" ] || stop "release.sh ended before its last line, so the release isn't done"
}
trap ended EXIT
readonly -f stop ended

# The plugin's settings and gates, read from the file beside this one. All of these and nothing else: what's missing,
# what's left over (a misspelled name is both) and a value that isn't one of those allowed stop here.
settings="plugin repo_tests strict_env allowed_skip bench_history github_ci github_wheel notes_file"
gates="gate_environment gate_before_tests gate_after_tests after_publish"
here="${BASH_SOURCE[0]%/*}"
[ "$here" != "${BASH_SOURCE[0]}" ] || here=.
here="$(cd "$here" && pwd -P)"
[ -f "$here/release_plugin.sh" ] || stop "$here/release_plugin.sh is missing: it holds the plugin's settings and gates"
unset $settings                       # none may come from the caller's environment
unset -f $gates
word="" known="" known_gates=""
known_gates=" $(compgen -A function | tr '\n' ' ') $gates "
known=" $(compgen -v | tr '\n' ' ') $settings "
nothing() { :; }                      # what a plugin writes into a gate it has no use for
known_gates="$known_gates nothing "
. "$here/release_plugin.sh"
set -euo pipefail
for word in $(compgen -v); do
  case "$known" in *" $word "*) ;; *) stop "release_plugin.sh sets $word, which release.sh doesn't know: is it misspelled?" ;; esac
done
for word in $(compgen -A function); do
  case "$known_gates" in *" $word "*) ;; *) stop "release_plugin.sh defines $word, which release.sh never calls: is it misspelled?" ;; esac
done
for word in $settings; do
  case "$word:$(declare -p "$word" 2>/dev/null || true)" in
    *:) stop "release_plugin.sh doesn't set $word" ;;
    repo_tests:"declare -a"*|strict_env:"declare -a"*) ;;
    repo_tests:*|strict_env:*) stop "release_plugin.sh must set $word as a list: $word=(...)" ;;
    *:"declare -a"*) stop "release_plugin.sh must set $word as one word, not as a list" ;;
    bench_history:*|github_ci:*|github_wheel:*|notes_file:*)
      case "${!word}" in yes|no) ;; *) stop "release_plugin.sh must set $word to yes or no, not to '${!word}'" ;; esac ;;
  esac
done
for word in $gates; do
  declare -F "$word" > /dev/null || stop "release_plugin.sh doesn't define $word (write 'nothing' in it if there's nothing to do)"
done
[[ "$plugin" =~ ^[a-z][a-z0-9]*$ ]] || stop "release_plugin.sh sets plugin to '$plugin', which isn't a name"
[ ${#repo_tests[@]} -gt 0 ] || stop "release_plugin.sh names no repo_tests"
[ "$github_ci" = yes ] || [ "$github_wheel" = no ] || stop "release_plugin.sh: github_wheel=yes needs github_ci=yes"
for word in ${strict_env[@]+"${strict_env[@]}"}; do
  [[ "$word" =~ ^[A-Z][A-Z0-9_]*=1$ ]] || stop "release_plugin.sh: strict_env holds NAME=1 only, not '$word'"
done
readonly $settings

usage="usage: RELEASE_SCAN='<command> [args...]' scripts/release.sh X.Y.Z"
scanned="the built wheel"
notes=""
if [ "$notes_file" = yes ]; then
  usage="$usage NOTES.md"; scanned="the built wheel and the release notes"; notes="${2:-}"
  [ $# -eq 2 ] || stop "$usage"
else
  [ $# -eq 1 ] || stop "$usage"
fi
v="$1"
[[ "$v" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || stop "not a version: $v"
if [ "$notes_file" = yes ]; then
  case "$notes" in /*) ;; *) notes="$PWD/$notes" ;; esac             # the script cds to the repo top below
  [ -f "$notes" ] || stop "no release notes at $notes"
fi
no_scan="RELEASE_SCAN must hold the release scan command, which gets $scanned; refusing to release"
[ -n "${RELEASE_SCAN:-}" ] || stop "RELEASE_SCAN is unset or empty. $no_scan"
case "$RELEASE_SCAN" in *$'\n'*) stop "RELEASE_SCAN holds more than one line. $no_scan" ;; esac
read -ra scan <<< "$RELEASE_SCAN"
[ ${#scan[@]} -gt 0 ] || stop "RELEASE_SCAN holds no command. $no_scan"
case "${scan[0]}" in /*) ;; */*) scan[0]="$PWD/${scan[0]}" ;; esac   # the same
command -v -- "${scan[0]}" >/dev/null || stop "RELEASE_SCAN's command isn't found: ${scan[0]}. $no_scan"

top="$(git rev-parse --show-toplevel)"
cd "$top"
# Another checkout's release.sh would bring that one's settings and gates.
[ "$here" -ef scripts ] || stop "this is $here/release.sh, and the checkout here is $top: run that one's own scripts/release.sh"
grep -qE "^__version__ = \"${v//./\\.}\"([[:space:]]|\$)" "src/$plugin/__init__.py" \
  || stop "src/$plugin/__init__.py is not at $v"
# A check that is off although the repo has what it needs, and a strict mode no test knows.
[ "$bench_history" = yes ] || [ ! -e scripts/bench_history.py ] \
  || stop "release_plugin.sh: bench_history=no, and this repo has scripts/bench_history.py"
[ "$github_wheel" = yes ] || ! grep -qs 'title=wheel::' .github/workflows/test.yml \
  || stop "release_plugin.sh: github_wheel=no, and this repo's test.yml says which wheel GitHub built"
for word in ${strict_env[@]+"${strict_env[@]}"}; do
  grep -rqF -- "${word%=1}" tests || stop "release_plugin.sh: strict_env sets ${word%=1}, which nothing in tests/ reads: is it misspelled?"
done
slug="RazorII/$plugin"
title="$plugin $v"
tag="v$v"
name="$plugin-$v-py3-none-any.whl"
publisher="RazorII"
noreply="1577315+RazorII@users.noreply.github.com"
py="${PYTHON:-python3}"
# A setting of the caller's own must not leave a test or a check out of a gate. PYTHON itself stays.
for word in $(compgen -e); do
  case "$word" in PYTHON?*|PYTEST?*|VIRTUAL_ENV) unset "$word" ;; esac
done
for word in ${strict_env[@]+"${strict_env[@]}"}; do unset "${word%=1}"; done
export PYTHONDONTWRITEBYTECODE=1
work="$(mktemp -d)"
echo "$title, release.sh $shared_version: bench_history=$bench_history github_ci=$github_ci github_wheel=$github_wheel notes_file=$notes_file"

own() {      # one of the plugin's gates. On a line of its own: after || or in an if, set -e doesn't stop inside it
  own_gate="$1"
  "$1"
  own_gate=""
  set -euo pipefail
}
strict() { env ${strict_env[@]+"${strict_env[@]}"} "$@"; }     # a command with the tests' strict mode on

# The tests run on what PYTHON's environment holds, so that has to be this checkout.
"$py" - "$plugin" <<'PY'
import importlib
import os
import sys
name = sys.argv[1]
try:
    module = importlib.import_module(name)
except ImportError as exc:
    sys.exit(f"PYTHON ({sys.executable}) can't import {name}: {exc}. Install this checkout there with its test extra")
found = os.path.dirname(os.path.realpath(module.__file__ or ""))
if found != os.path.realpath(os.path.join("src", name)):
    sys.exit(f"PYTHON ({sys.executable}) imports {name} from {found}, not from this checkout, so the tests would test "
             "other code: use an environment this checkout is installed in")
PY
own gate_environment

# The commit this run is about. HEAD can move while the gates run (another terminal, another session), so it's read
# once, and everything below names the commit itself.
no_head="couldn't read which commit HEAD is"
no_status="git status failed, so nobody knows whether the tree is clean"
head_sha="$(git rev-parse --verify 'HEAD^{commit}')" && [ -n "$head_sha" ] || stop "$no_head"
unmoved() {
  local now changes branch
  now="$(git rev-parse --verify 'HEAD^{commit}')" || stop "$no_head"
  branch="$(git symbolic-ref --short -q HEAD || true)"
  changes="$(git status --porcelain --untracked-files=all)" || stop "$no_status"
  if [ "$now" != "$head_sha" ] || [ "$branch" != main ] || [ -n "$changes" ]; then
    stop "this checkout changed while the release ran ($1): it was main at $head_sha with a clean tree, now it's ${branch:-a detached HEAD} at $now${changes:+ with uncommitted changes}. Nothing is tagged; run this again"
  fi
}

"$py" -m pytest -q -p no:cacheprovider tests/test_release.py
# Each git answer gets a line of its own: inside a test or a pipe, a git that fails would look like a git with
# nothing to say. A setting can hide untracked files, so they are asked for.
changes="$(git status --porcelain --untracked-files=all)" || stop "$no_status"
[ -z "$changes" ] || stop "commit everything first"
# A release is cut from main: pushing another branch's commit would tag a commit main doesn't have. symbolic-ref ends
# with 1 on a detached HEAD.
branch="$(git symbolic-ref --short -q HEAD || true)"
[ "$branch" = main ] || stop "release from main: this checkout is on ${branch:-a detached HEAD}"

# What is asked of GitHub below is asked about $slug, so what is pushed must go there too. These are the addresses
# git really uses, with every rewriting in its settings applied, and all of them if there are several.
fetch_url="$(git remote get-url origin)"
push_url="$(git remote get-url --push --all origin)"
for url in "$fetch_url" "$push_url"; do
  case "$url" in
    "https://github.com/$slug"|"https://github.com/$slug.git"|"git@github.com:$slug"|"git@github.com:$slug.git"|"ssh://git@github.com/$slug"|"ssh://git@github.com/$slug.git") ;;
    *) stop "origin must be GitHub's $slug to fetch from and to push to; found: ${url##*@}" ;;
  esac
done

# A fresh clone takes the global git identity, so check every commit GitHub doesn't have yet, and the identity the
# tag will carry, before anything is pushed.
cfg_name="$(git config user.name || true)"
cfg_email="$(git config user.email || true)"
[ -n "$cfg_name" ] && [ -n "$cfg_email" ] || stop "git config user.name and user.email must be set in this checkout ($publisher, $noreply); found: '${cfg_name}' '${cfg_email}'"
# ls-remote --exit-code: 0 means GitHub has a main, 2 means it has none; anything else is a failure to ask,
# which must never pass for "no main" (that would check a different set of commits).
range="$head_sha"
rc=0
git ls-remote --exit-code --heads origin main > /dev/null 2> "$work/ls-remote.err" || rc=$?
case "$rc" in
  0)
    git fetch --quiet origin main
    git merge-base --is-ancestor FETCH_HEAD "$head_sha" || stop "GitHub's main has commits this checkout lacks (a merged pull request?): git pull --ff-only origin main first"
    range="FETCH_HEAD..$head_sha" ;;
  2) ;;
  *) stop "couldn't ask GitHub for its main branch (git ls-remote exit $rc): $(head -n 1 "$work/ls-remote.err")" ;;
esac
who="$publisher <$noreply>"
people="$(git log --format='%an <%ae>%n%cn <%ce>' "$range")" || stop "git log failed, so nobody knows who made the commits of this release"
people="$(printf '%s\n' "${people:-$who}" "$cfg_name <$cfg_email>" | sort -u)"
[ "$people" = "$who" ] || stop "commits and the tag must be by $who (git config user.name and user.email); found: ${people//$'\n'/, }"

# The benchmark history: this version has an entry (a run, or why there's none), and what is drawn from it is current.
if [ "$bench_history" = yes ]; then
  "$py" scripts/bench_history.py check --version "$v"
  "$py" scripts/bench_history.py render --check
fi
own gate_before_tests

cat > "$work/helper.py" <<'PY'
"""release.sh's helper: read pytest's report, the wheel, the release notes and GitHub's answers."""
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SLUG = os.environ["SLUG"]
MARK = "<…>"            # where the wheel's SHA-256 goes in the release notes


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def no_skips(report, rc, allowed):
    """Every test ran and passed. A test may skip for one reason only, the one in ``allowed`` ('' for none)."""
    root = ET.parse(report).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    count = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "skipped", "failures", "errors")}
    reasons = [str(e.get("message") or "").removeprefix("Skipped: ") for e in root.iter("skipped")]
    every = max(count["skipped"], len(reasons))
    skipped = every - sum(1 for r in reasons if allowed and r.startswith(allowed))
    if int(rc) != 0 or skipped or count["failures"] or count["errors"] or count["tests"] <= every:
        die(f"the repo-level tests must all run and pass: {count['tests']} tests, {skipped} skipped, "
            f"{count['failures']} failed, {count['errors']} errors (pytest exit {rc})")


def wheel(folder, name):
    """The folder holds exactly this release's wheel; prints its SHA-256."""
    built = sorted(p.name for p in Path(folder).glob("*.whl"))
    if built != [name]:
        die(f"tools/build_wheel.py built {built}, expected [{name!r}]")
    print(hashlib.sha256((Path(folder) / name).read_bytes()).hexdigest())


def notes(source, sha, filled, version):
    """The release notes with the wheel's SHA-256 in place of their one mark, written to ``filled``."""
    try:
        text = Path(source).read_bytes().decode("utf-8")
    except (OSError, ValueError) as exc:
        die(f"couldn't read the release notes as UTF-8: {exc}")
    if MARK not in text:
        die(f"the release notes have no {MARK} for the wheel's SHA-256")
    # Neither 9.9.9.1 nor 9.9.9-rc1 names 9.9.9; a full stop after it is fine, and so is the wheel's file name.
    this = rf"(?<![0-9.]){re.escape(version)}(?!\w|(?!-py3-none-any\.whl)[.+-]\w)"
    if not re.search(this, text):
        die(f"the release notes don't name {version}: are they another release's?")
    if not re.search(r"\w", re.sub(rf"v?{this}", "", text.replace(MARK, ""))):
        die(f"the release notes say nothing but {version} and {MARK}")
    text = text.replace(MARK, sha, 1)
    if MARK in text:
        die(f"the release notes still have a {MARK} once the wheel's SHA-256 is filled in: only that one may be open")
    Path(filled).write_bytes(text.encode("utf-8"))


def gh_answer(path, err, rc, what):
    """The JSON gh api printed, or None for a 404. Any other failure (auth, network, rate limit)
    stops here with gh's own words, so a setting that is on is never reported as off."""
    try:
        body = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        body = None
    try:
        said = [ln.strip() for ln in Path(err).read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        said = []
    if int(rc) == 0:
        if body is None:
            die(f"couldn't read {what} for {SLUG}: GitHub's answer isn't JSON")
        return body
    if any("HTTP 404" in ln for ln in said) or (
            isinstance(body, dict) and (str(body.get("status")) == "404" or body.get("message") == "Not Found")):
        return None
    die(f"couldn't read {what} for {SLUG}: " + (said[0] if said else f"gh api exited {rc}"))


def immutable(path, err, rc):
    """The endpoint answers 404 while immutable releases are off, and 200 {enabled: false} too."""
    answer = gh_answer(path, err, rc, "the immutable-releases setting")
    if not (isinstance(answer, dict) and answer.get("enabled") is True):
        die(f"immutable releases are off for {SLUG}: turn them on in the repo's settings "
            "(Settings, General, Releases) before tagging")


def ci_done(path, err, rc, head):
    """test.yml has run on the commit, and no run of it is still going."""
    answer = gh_answer(path, err, rc, f"test.yml's runs on {head}")
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        die(f"couldn't read test.yml's runs on {head}: GitHub's answer has no workflow_runs list")
    mine = [r for r in runs if isinstance(r, dict) and r.get("head_sha") == head]
    if not mine:
        die(f"test.yml hasn't run on {head}: push it to a branch and wait for ci-ok")
    going = [str(r.get("status")) for r in mine if r.get("status") != "completed"]
    if going:
        die(f"test.yml is still running on {head} ({', '.join(going)}): wait for it, then run this again")


def ci_green(path, err, rc, head, wheel_job):
    """Every run of test.yml's jobs on the commit is finished and green; prints the ids of the ci-ok ones. A commit can
    have several of each, one for a push and one for a pull request. Any app may put a check run of any name on a
    commit, so another app's doesn't count; nor do other workflows' (after publishing, the provenance may be running)."""
    answer = gh_answer(path, err, rc, f"the check runs of {head}")
    if answer is None:
        die(f"GitHub has no commit {head}: push it to a branch and wait for ci-ok")
    runs = answer.get("check_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        die(f"couldn't read the check runs of {head}: GitHub's answer has no check_runs list")
    if (answer.get("total_count") or 0) > len(runs):
        die(f"GitHub has {answer['total_count']} check runs on {head} and listed only {len(runs)}, "
            "so a red one could be among the rest: look at the commit's checks")
    ours = [r for r in runs if isinstance(r, dict) and r.get("head_sha") == head
            and isinstance(r.get("app"), dict) and r["app"].get("slug") == "github-actions"
            and re.fullmatch(r"ci-ok|wheel|test \(.*\)", str(r.get("name") or ""))]
    for name in ("ci-ok", "wheel") if wheel_job == "yes" else ("ci-ok",):
        if not any(r["name"] == name for r in ours):
            die(f"no {name} check run by GitHub Actions on {head} yet: push it to a branch and wait for ci-ok")
    for r in ours:
        if r.get("status") != "completed":
            die(f"{r['name']} on {head} hasn't finished ({r.get('status')}): wait for ci-ok")
        if r.get("conclusion") != "success":
            die(f"{r['name']} on {head} concluded {r.get('conclusion')}: run its failed jobs again on GitHub, or fix "
                "it and push, and wait for ci-ok")
    print(" ".join(str(r["id"]) for r in ours if r["name"] == "ci-ok"))


def same_wheel(path, err, rc, head, sha, name):
    """What GitHub's Mac said it built is the wheel this script publishes. ci-ok passes it on: a job that "Re-run failed
    jobs" leaves out gets a new check run without its annotations, and ci-ok always runs again. test.yml writes either
    "commit <commit> builds <wheel> sha256:<hash>" or "<hash>  <wheel>". A pull request's run builds a merge, which is
    another commit, so where that is named it says nothing about this one: prints other then."""
    answer = gh_answer(path, err, rc, "ci-ok's annotations")
    said = [str(a.get("message") or "").strip() for a in answer if isinstance(a, dict) and a.get("title") == "wheel"
            ] if isinstance(answer, list) else []
    said = [line for line in said if line]
    if len(said) != 1:
        die(f"ci-ok on {head} has {len(said)} annotations titled wheel, expected one with the wheel's SHA-256")
    m = re.fullmatch(r"commit (\S+) builds (\S+) sha256:([0-9a-f]{64})", said[0])
    commit, built = (m[1], (m[3], m[2])) if m else (head, tuple(said[0].split()))
    if commit != head:
        print("other")
        return
    if built != (sha, name):
        die(f"GitHub's Mac built another wheel from {head}: {' '.join(built)}. This Mac built {sha} {name}. "
            "provenance.yml could never attest it: compare the Python and zlib versions")
    print("same")


def assets(release, sha, name):
    """What keeps the release from holding exactly the wheel at its digest, and whether GitHub
    hasn't given the wheel a digest yet."""
    attached = release.get("assets") or []
    ours = [a for a in attached if a.get("name") == name]
    problems, pending = [], False
    if not ours:
        problems.append(f"{name} isn't attached")
    elif ours[0].get("digest") is None:
        pending = True
    elif ours[0].get("digest") != f"sha256:{sha}":
        problems.append(f"{name} has digest {ours[0].get('digest')}, the built wheel is sha256:{sha}")
    problems += [f"{a.get('name')} is attached, and only {name} belongs there"
                 for a in attached if a.get("name") != name]
    return problems, pending


def state(listing, tag, sha, name):
    """missing | draft-empty | draft-complete | published, and the release id."""
    found = [r for r in json.loads(Path(listing).read_text(encoding="utf-8")) if r.get("tag_name") == tag]
    if not found:
        print("missing 0")
        return
    if len(found) > 1:
        die(f"GitHub has {len(found)} releases for {tag}: delete the extra drafts on GitHub, then run this again")
    rel = found[0]
    if not rel.get("draft"):
        print(f"published {rel['id']}")
        return
    if not rel.get("assets"):
        print(f"draft-empty {rel['id']}")
        return
    problems, _pending = assets(rel, sha, name)
    if problems:
        die(f"the {tag} draft holds something other than {name} at sha256:{sha}: " + "; ".join(problems)
            + ". A draft can still change: delete those assets on GitHub, then run this again")
    print(f"draft-complete {rel['id']}")


def check(path, tag, sha, name, mode):
    """mode draft: exactly the wheel at its digest, still a draft; prints ok, or pending while GitHub
    hasn't given the wheel a digest yet. mode published: the same, published and immutable."""
    rel = json.loads(Path(path).read_text(encoding="utf-8"))
    if rel.get("tag_name") != tag:
        die(f"GitHub answered with the release for {rel.get('tag_name')!r}, not {tag}")
    problems, pending = assets(rel, sha, name)
    if mode == "draft":
        if not rel.get("draft"):
            problems.append("it's no longer a draft")
        if problems:
            die(f"the {tag} draft: " + "; ".join(problems)
                + ". A draft can still change: delete those assets on GitHub, then run this again")
        print("pending" if pending else "ok")
        return
    if pending:
        problems.append(f"GitHub gives {name} no digest")
    if rel.get("draft"):
        problems.append("it's still a draft")
    if rel.get("immutable") is not True:
        problems.append("it isn't immutable")
    if problems:
        die(f"the {tag} release: " + "; ".join(problems)
            + ". A published release never changes: fix it with the next patch version")
    print("ok")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    {"no-skips": no_skips, "wheel": wheel, "notes": notes, "immutable": immutable, "ci-done": ci_done, "ci-green": ci_green,
     "same-wheel": same_wheel, "state": state, "check": check}[cmd](*args)
PY
helper() { SLUG="$slug" "$py" "$work/helper.py" "$@"; }

# Gate 1: the repo-level tests, strict. What strict means is each test's own: a missing document or a left-over TBD
# marker fails instead of skipping.
rc=0
strict "$py" -m pytest -q -p no:cacheprovider -rs --junitxml "$work/repo.xml" "${repo_tests[@]}" || rc=$?
[ -f "$work/repo.xml" ] || stop "the repo-level tests didn't run (pytest exit $rc)"
helper no-skips "$work/repo.xml" "$rc" "$allowed_skip"

# Gate 2: the plugin's own tests.
own gate_after_tests

# Gate 3: immutable releases on. The endpoint answers 404 while they're off; any other gh failure is reported as
# itself.
rc=0
gh api "repos/$slug/immutable-releases" > "$work/immutable.json" 2> "$work/immutable.err" || rc=$?
helper immutable "$work/immutable.json" "$work/immutable.err" "$rc"

# Gate 4: GitHub's own run of the tests is over and green on exactly this commit. The commit isn't asked to be
# GitHub's main: main moves only with the tag, below.
ci_runs=""
if [ "$github_ci" = yes ]; then
  rc=0
  gh api "repos/$slug/actions/workflows/test.yml/runs?head_sha=$head_sha&per_page=100" > "$work/runs.json" 2> "$work/runs.err" || rc=$?
  helper ci-done "$work/runs.json" "$work/runs.err" "$rc" "$head_sha"
  rc=0
  gh api "repos/$slug/commits/$head_sha/check-runs?per_page=100" > "$work/checks.json" 2> "$work/checks.err" || rc=$?
  ci_runs="$(helper ci-green "$work/checks.json" "$work/checks.err" "$rc" "$head_sha" "$github_wheel")"
fi

# Gate 5: the wheel, built twice, each time from its own clean export of the commit. Both must be one file: anybody
# can then rebuild it from the tag. The helper hashes the first copy, which is the file uploaded below.
for word in dist again; do
  "$py" tools/build_wheel.py --commit "$head_sha" --out "$work/$word" > "$work/$word.txt"
done
sha="$(helper wheel "$work/dist" "$name")"
again="$(helper wheel "$work/again" "$name")"
[ "$sha" = "$again" ] || stop "the wheel built twice from one commit gave two files: sha256:$sha and sha256:$again"
wheel="$work/dist/$name"
echo "$name is built from $head_sha, sha256:$sha"
unmoved "by the time the wheel was built"

# Gate 6: GitHub's Mac built the same bytes from this commit.
if [ "$github_wheel" = yes ]; then
  same=other
  for id in $ci_runs; do
    rc=0
    gh api "repos/$slug/check-runs/$id/annotations?per_page=100" > "$work/said.json" 2> "$work/said.err" || rc=$?
    said="$(helper same-wheel "$work/said.json" "$work/said.err" "$rc" "$head_sha" "$sha" "$name")"
    [ "$said" = other ] || same="$said"
  done
  [ "$same" = same ] || stop "GitHub's ci-ok names no wheel built from $head_sha: run its CI again, then this"
  echo "GitHub's Mac builds the same wheel"
fi

# The notes: the wheel's SHA-256 goes into them before the scan, so the scan reads what is published.
create_notes=(--notes "$title. Release notes follow.")
edit_notes=()                         # without a notes file, a draft keeps what somebody may have written into it
published=("$wheel")
if [ "$notes_file" = yes ]; then
  helper notes "$notes" "$sha" "$work/release-notes.md" "$v"
  create_notes=(--notes-file "$work/release-notes.md")
  edit_notes=(--notes-file "$work/release-notes.md")
  published=("$wheel" "$work/release-notes.md")
fi

# Gate 7: the release scan, on what this release publishes.
"${scan[@]}" "${published[@]}" || stop "the release scan stopped the release: see its findings above"

# What was tested, built and scanned has to be what gets the tag.
unmoved "right before the tag"

# The tag. A rerun after a failed push finds its own annotated tag already on the commit and pushes it again. A tag
# anywhere else, a lightweight one, a tag of another tag (whose message would be published too) or one with another
# message stops here, and git tag -a never replaces one.
tag_type="$(git cat-file -t "refs/tags/$tag" 2>/dev/null || true)"
if [ -n "$tag_type" ]; then
  if [ "$tag_type" != tag ] || [ "$(git for-each-ref --format='%(object)' "refs/tags/$tag")" != "$head_sha" ]; then
    stop "fatal: tag '$tag' already exists and isn't this release's annotated tag on $head_sha; it is never replaced"
  fi
  said="$(git for-each-ref --format='%(contents:subject)|%(contents:body)' "refs/tags/$tag")"
  [ "$said" = "$title|" ] || stop "fatal: tag '$tag' already exists with another message than '$title': ${said%|}. Delete it (git tag -d $tag) and run this again"
else
  git tag -a "$tag" -m "$title" "$head_sha"
fi
tagger="$(git for-each-ref --format='%(taggername) %(taggeremail)' "refs/tags/$tag")"
[ "$tagger" = "$who" ] || stop "the tag $tag must be by $who; it is by $tagger. Delete it (git tag -d $tag), fix the identity, and run this again"

# --atomic: main and the tag land together or not at all, so a refused tag can't leave main published without its
# release. The commit is named, so a newer one isn't pushed along, and no other tag goes with it.
git -c push.followTags=false push --atomic origin "$head_sha:refs/heads/main" "refs/tags/$tag"
there="$(git ls-remote origin "refs/tags/$tag")"
[ "${there%%[[:space:]]*}" = "$(git rev-parse "refs/tags/$tag")" ] || stop "$tag did not reach GitHub; it answers: ${there:-nothing}"
echo "$tag is on GitHub"

# The release: draft, wheel, digest, publish. A rerun picks up wherever the last run stopped. The listing holds
# drafts, which the releases/tags endpoint never returns.
gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
st="$(helper state "$work/releases.json" "$tag" "$sha" "$name")"
state="${st%% *}"; id="${st##* }"
if [ "$state" = published ]; then
  echo "$tag was already published: it is only checked${notes:+; it keeps the notes it has, and $notes was NOT applied}"
fi
if [ "$state" = missing ]; then
  gh release create "$tag" --repo "$slug" --verify-tag --draft --title "$title" "${create_notes[@]}"
  # GitHub's release listing can lag the create by a few seconds, so look again before giving up.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
    st="$(helper state "$work/releases.json" "$tag" "$sha" "$name")"
    state="${st%% *}"; id="${st##* }"
    [ "$state" = missing ] || break
    sleep 3
  done
  [ "$state" = draft-empty ] || stop "the $tag draft didn't appear on GitHub (state: $state)"
fi
if [ "$state" = draft-empty ]; then
  gh release upload "$tag" "$wheel" --repo "$slug"
fi
if [ "$state" != published ]; then
  # GitHub works out an asset's digest as it stores the file; give it a few seconds before giving up.
  verdict=pending
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    gh api "repos/$slug/releases/$id" > "$work/draft.json"
    verdict="$(helper check "$work/draft.json" "$tag" "$sha" "$name" draft)"
    [ "$verdict" = pending ] || break
    sleep 3
  done
  [ "$verdict" = ok ] || stop "GitHub hasn't given $name on the $tag draft a digest yet: run this again in a minute"
  # The title again, and no pre-release: a draft from an earlier run, or one made by hand, may differ.
  gh release edit "$tag" --repo "$slug" --title "$title" --prerelease=false ${edit_notes[@]+"${edit_notes[@]}"} --draft=false
fi
gh api "repos/$slug/releases/$id" > "$work/published.json"
helper check "$work/published.json" "$tag" "$sha" "$name" published > /dev/null
echo "$tag is published as an immutable release, with $name at sha256:$sha"
own after_publish
finished=yes

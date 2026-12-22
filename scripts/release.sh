#!/usr/bin/env bash
# Tag a gdocout release, push it, publish it as an immutable GitHub release with its wheel, and prove it.
#
# The Claude plugin's marketplace serves GitHub's main, so main moves only together with the tag, in one push. The
# release ships one asset, gdocout-X.Y.Z-py3-none-any.whl, which the README's install line names. Nothing in the
# repo pins the wheel's SHA-256: it is taken from the file this script builds and uploads, and written into the
# release notes.
# `git push --follow-tags` skips lightweight tags, so a tag can stay local without anyone noticing.
#
# Before anything is tagged this script refuses unless:
#   - the version is X.Y.Z, the release notes are a file, and RELEASE_SCAN names a command that is found (below);
#     these are checked before anything else runs;
#   - src/gdocout/__init__.py's __version__ line says that version;
#   - tests/test_release.py passes, the tree is clean (untracked files count), this checkout is on main, and origin
#     is GitHub's RazorII/gdocout. The commit checked out now is the one released: the wheel is built from it, the
#     tag is put on it and it is pushed, by its hash. If HEAD, the branch or the tree is something else after the
#     wheel is built, or right before the tag, the script stops;
#   - every commit that isn't on GitHub's main yet, and the name and email git will put on the tag,
#     are RazorII's, with RazorII's GitHub noreply address as both author and committer email. What
#     GitHub's main already has stays as it is: a contributor's merged pull request keeps its own
#     names, under the merge commit GitHub wrote. This checkout must contain GitHub's main;
#   - Gate 1: the repo-level tests pass in strict mode with nothing skipped (a missing document or a
#     left-over TBD marker fails instead of skipping);
#   - Gate 2: the whole offline suite passes (the live Google tests are CI's job);
#   - Gate 3: GitHub's immutable releases are on for the repo, so a published release, its tag and
#     its wheel can never change;
#   - Gate 4: the wheel builds from a clean export of that commit (tools/build_wheel.py), and its SHA-256, hashed
#     here from the very file this script uploads, fills the one <…> in the release notes. Notes without that mark,
#     with one left over, without this version's number or with no other words stop the release;
#   - Gate 5: the release scan (RELEASE_SCAN) finds nothing in that wheel or in the filled-in notes;
#   - Gate 6: GitHub Actions has run test.yml on exactly this commit, no such run is still going, the newest ci-ok
#     check run by GitHub Actions concluded success, and CI's wheel job got the same SHA-256 as Gate 4. The commit
#     isn't on main yet: push it to a branch first, and CI runs on it there. This script's own push starts CI on the
#     commit once more, on main, and the script doesn't wait for that. A rerun after the push asks Gate 6 again: it
#     refuses while that run is going, and once it's done its ci-ok is the newest and decides. Until GitHub lists
#     that run, the branch's still counts.
# Then it makes the annotated tag (a rerun accepts this release's own: annotated, with its message, on this commit),
# checks the tagger like the commits, pushes the commit to main and the tag in one --atomic push that takes no other
# tag along, and checks that this very tag is on GitHub. Then, in GitHub's documented order for immutable releases: it
# creates the release as a draft with the filled-in notes, uploads the wheel, checks that the draft holds exactly that
# one asset at the built wheel's digest, publishes it with this title and these notes, not as a pre-release, and
# checks that the published release is immutable with the same digest. A rerun resumes: a draft without the wheel gets
# it, a draft with the wheel at that digest is published, and a published release is only checked: it keeps its notes,
# and the script says so. A draft holding anything else stops the release until that asset is deleted on GitHub. A
# published release is never edited to change what it ships: a mistake is fixed by the next patch version.
#
# usage: RELEASE_SCAN='<command> [args...]' scripts/release.sh X.Y.Z NOTES.md
# NOTES.md: the release notes, UTF-8, naming the version, with one <…> where the wheel's SHA-256 goes (exactly that
# mark: <wheel> is ordinary text). A relative path is taken from where you start the script. Keep the file outside the
# repo, or the tree isn't clean.
# Environment: PYTHON (default python3) has gdocout[test] installed; uv is on PATH (or UV names
# it) for tools/build_wheel.py's build. RELEASE_SCAN is required: the maintainer's release scan, a
# command (split on whitespace, never globbed; one line) that is run with the built wheel and the filled-in notes as
# its last two arguments (a relative command path is taken from where you start the script). A non-zero exit
# stops the release before anything is tagged. Without RELEASE_SCAN, or when its command isn't
# found, the script refuses to run at all.
set -euo pipefail
usage="usage: RELEASE_SCAN='<command> [args...]' scripts/release.sh X.Y.Z NOTES.md"
v="${1:?$usage}"
notes="${2:?$usage}"
[ $# -eq 2 ] || { echo "$usage" >&2; exit 1; }
[[ "$v" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || { echo "not a version: $v" >&2; exit 1; }
case "$notes" in /*) ;; *) notes="$PWD/$notes" ;; esac   # the script cds to the repo top below
[ -f "$notes" ] || { echo "no release notes at $notes" >&2; exit 1; }
no_scan="RELEASE_SCAN must hold the release scan command, which gets the built wheel and the release notes as its arguments; refusing to release"
[ -n "${RELEASE_SCAN:-}" ] || { echo "RELEASE_SCAN is unset or empty. $no_scan" >&2; exit 1; }
case "$RELEASE_SCAN" in *$'\n'*) echo "RELEASE_SCAN holds more than one line. $no_scan" >&2; exit 1 ;; esac
read -ra scan <<< "$RELEASE_SCAN"
[ ${#scan[@]} -gt 0 ] || { echo "RELEASE_SCAN holds no command. $no_scan" >&2; exit 1; }
case "${scan[0]}" in /*) ;; */*) scan[0]="$PWD/${scan[0]}" ;; esac   # the same
command -v -- "${scan[0]}" >/dev/null || { echo "RELEASE_SCAN's command isn't found: ${scan[0]}. $no_scan" >&2; exit 1; }
cd "$(git rev-parse --show-toplevel)"
grep -qE "^__version__ = \"${v//./\\.}\"([[:space:]]|\$)" src/gdocout/__init__.py \
  || { echo "src/gdocout/__init__.py is not at $v" >&2; exit 1; }
slug="RazorII/gdocout"
tag="v$v"
name="gdocout-$v-py3-none-any.whl"
publisher="RazorII"
noreply="1577315+RazorII@users.noreply.github.com"
py="${PYTHON:-python3}"
export PYTHONDONTWRITEBYTECODE=1
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

"$py" -m pytest -q -p no:cacheprovider tests/test_release.py
# Each git answer gets a line of its own: inside a test or a pipe, a git that fails would look like a git with
# nothing to say. A setting can hide untracked files, so they are asked for.
changes="$(git status --porcelain --untracked-files=all)"
[ -z "$changes" ] || { echo "commit everything first" >&2; exit 1; }
# A release is cut from main: pushing HEAD from another branch would publish that branch and tag a commit
# main doesn't have. symbolic-ref ends with 1 on a detached HEAD.
branch="$(git symbolic-ref --short -q HEAD || true)"
[ "$branch" = main ] || { echo "release from main: this checkout is on ${branch:-a detached HEAD}" >&2; exit 1; }
# The commit this run is about. HEAD can move while the gates run (another terminal, another session), so
# everything below names the commit itself.
head_sha="$(git rev-parse --verify 'HEAD^{commit}')"
unmoved() {   # call it on a line of its own: after || or in an if, set -e doesn't stop at a failing git
  local now changes branch
  now="$(git rev-parse --verify 'HEAD^{commit}')"
  branch="$(git symbolic-ref --short -q HEAD || true)"
  changes="$(git status --porcelain --untracked-files=all)"
  if [ "$now" != "$head_sha" ] || [ "$branch" != main ] || [ -n "$changes" ]; then
    echo "this checkout changed while the release ran ($1): it was main at $head_sha with a clean tree, now it's ${branch:-a detached HEAD} at $now${changes:+ with uncommitted changes}. Nothing is tagged; run this again" >&2
    exit 1
  fi
}

# What is asked of GitHub below is asked about $slug, so what is pushed must go there too. These are the addresses
# git really uses, with every rewriting in its settings applied, and all of them if there are several.
fetch_url="$(git remote get-url origin)"
push_url="$(git remote get-url --push --all origin)"
for url in "$fetch_url" "$push_url"; do
  case "$url" in
    "https://github.com/$slug"|"https://github.com/$slug.git"|"git@github.com:$slug"|"git@github.com:$slug.git"|"ssh://git@github.com/$slug"|"ssh://git@github.com/$slug.git") ;;
    *) echo "origin must be GitHub's $slug to fetch from and to push to; found: ${url##*@}" >&2; exit 1 ;;
  esac
done

# gdocout is published as RazorII. A fresh clone takes the global git identity, so check every
# commit GitHub doesn't have yet, and the identity the tag will carry, before anything is pushed.
cfg_name="$(git config user.name || true)"
cfg_email="$(git config user.email || true)"
[ -n "$cfg_name" ] && [ -n "$cfg_email" ] || { echo "git config user.name and user.email must be set in this checkout ($publisher, $noreply); found: '${cfg_name}' '${cfg_email}'" >&2; exit 1; }
# ls-remote --exit-code: 0 means GitHub has a main, 2 means it has none; anything else is a failure to ask,
# which must never pass for "no main" (that would check a different set of commits).
range="$head_sha"
rc=0
git ls-remote --exit-code --heads origin main > /dev/null 2> "$work/ls-remote.err" || rc=$?
case "$rc" in
  0)
    git fetch --quiet origin main
    git merge-base --is-ancestor FETCH_HEAD "$head_sha" || { echo "GitHub's main has commits this checkout lacks (a merged pull request?): git pull --ff-only origin main first" >&2; exit 1; }
    range="FETCH_HEAD..$head_sha" ;;
  2) ;;
  *) echo "couldn't ask GitHub for its main branch (git ls-remote exit $rc): $(head -n 1 "$work/ls-remote.err")" >&2; exit 1 ;;
esac
who="$publisher <$noreply>"
people="$(git log --format='%an <%ae>%n%cn <%ce>' "$range")"
people="$(printf '%s\n' "${people:-$who}" "$cfg_name <$cfg_email>" | sort -u)"
[ "$people" = "$who" ] || { echo "commits and the tag must be by $who (git config user.name and user.email); found: ${people//$'\n'/, }" >&2; exit 1; }

cat > "$work/helper.py" <<'PY'
"""release.sh's helper: read pytest's report, the wheel, the release notes and GitHub's answers."""
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SLUG = "RazorII/gdocout"
MARK = "<…>"            # where the wheel's SHA-256 goes in the release notes


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def no_skips(report, rc):
    root = ET.parse(report).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    count = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "skipped", "failures", "errors")}
    if int(rc) != 0 or count["skipped"] or count["failures"] or count["errors"] or not count["tests"]:
        die(f"the repo-level tests must all run and pass: {count['tests']} tests, {count['skipped']} skipped, "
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
    this = rf"(?<![0-9.]){re.escape(version)}(?!\.?[0-9])"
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


def newest(path, err, rc, head, name):
    """GitHub Actions' newest check run of that name on the commit; it has to have passed. Any app may put a check
    run of any name on a commit, so another app's doesn't count."""
    answer = gh_answer(path, err, rc, f"the check runs of {head}")
    if answer is None:
        die(f"GitHub has no commit {head}: push it to a branch and wait for ci-ok")
    runs = answer.get("check_runs") if isinstance(answer, dict) else None
    if not isinstance(runs, list):
        die(f"couldn't read the check runs of {head}: GitHub's answer has no check_runs list")
    mine = [r for r in runs if isinstance(r, dict) and r.get("name") == name and r.get("head_sha") == head
            and isinstance(r.get("app"), dict) and r["app"].get("slug") == "github-actions"]
    if not mine:
        die(f"no {name} check run by GitHub Actions on {head} yet: push it to a branch and wait for ci-ok")
    latest = max(mine, key=lambda r: r.get("id") if isinstance(r.get("id"), int) else -1)
    if latest.get("status") != "completed":
        die(f"{name} on {head} hasn't finished ({latest.get('status')}): wait for ci-ok")
    if latest.get("conclusion") != "success":
        die(f"{name} on {head} concluded {latest.get('conclusion')}: fix it, push and wait for ci-ok")
    return latest


def ci_ok(path, err, rc, head):
    newest(path, err, rc, head, "ci-ok")


def ci_wheel(path, err, rc, head):
    """Prints the id of the wheel job's check run, which carries the SHA-256 of CI's wheel."""
    print(newest(path, err, rc, head, "wheel").get("id"))


def same_wheel(path, err, rc, sha, name):
    """CI's wheel job built the same bytes: its annotation titled wheel says what tools/build_wheel.py printed."""
    answer = gh_answer(path, err, rc, "the annotations of CI's wheel job")
    said = [str(a.get("message")).split() for a in answer if isinstance(a, dict) and a.get("title") == "wheel"
            ] if isinstance(answer, list) else []
    if len(said) != 1:
        die(f"CI's wheel job has {len(said)} annotations titled wheel, expected one with the wheel's SHA-256")
    if said[0] != [sha, name]:
        die(f"CI built another wheel from this commit: {' '.join(said[0])}, here it's {sha}  {name}. provenance.yml "
            "would refuse it after the release: compare the Python and zlib versions")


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
    {"no-skips": no_skips, "wheel": wheel, "notes": notes, "immutable": immutable, "ci-done": ci_done, "ci-ok": ci_ok,
     "ci-wheel": ci_wheel, "same-wheel": same_wheel, "state": state, "check": check}[cmd](*args)
PY
helper() { "$py" "$work/helper.py" "$@"; }

# Gate 1: the repo-level tests, strict. A missing document or a left-over TBD marker fails instead of skipping.
rc=0
GDOCOUT_RELEASE_STRICT=1 "$py" -m pytest -q -p no:cacheprovider -rs --junitxml "$work/repo.xml" \
  tests/test_release.py tests/test_plugin_folder.py tests/test_build_wheel.py \
  tests/test_docs.py tests/test_workflows.py || rc=$?
[ -f "$work/repo.xml" ] || { echo "the repo-level tests didn't run (pytest exit $rc)" >&2; exit 1; }
helper no-skips "$work/repo.xml" "$rc"

# Gate 2: the whole offline suite.
"$py" -m pytest -q -p no:cacheprovider

# Gate 3: immutable releases on. The endpoint answers 404 while they're off; any other gh failure
# is reported as itself.
rc=0
gh api "repos/$slug/immutable-releases" > "$work/immutable.json" 2> "$work/immutable.err" || rc=$?
helper immutable "$work/immutable.json" "$work/immutable.err" "$rc"

# Gate 4: what ships. build_wheel.py builds the wheel from a clean
# export of the commit; the helper hashes the copy it kept, which is the file uploaded below, and fills that SHA-256 into
# the release notes.
"$py" tools/build_wheel.py --commit "$head_sha" --out "$work/dist" > "$work/built.txt"
sha="$(helper wheel "$work/dist" "$name")"
wheel="$work/dist/$name"
helper notes "$notes" "$sha" "$work/release-notes.md" "$v"
given="$notes"
notes="$work/release-notes.md"
echo "$name is built from $head_sha, sha256:$sha"
unmoved "by the time the wheel was built"

# Gate 5: the release scan on the wheel this release ships and the notes it is published with.
"${scan[@]}" "$wheel" "$notes" || { echo "the release scan stopped the release: see its findings above" >&2; exit 1; }

# Gate 6: CI passed on exactly this commit, and built the same wheel. The commit isn't asked to be GitHub's main:
# main moves only with the tag, below.
rc=0
gh api "repos/$slug/actions/workflows/test.yml/runs?head_sha=$head_sha&per_page=100" > "$work/runs.json" 2> "$work/runs.err" || rc=$?
helper ci-done "$work/runs.json" "$work/runs.err" "$rc" "$head_sha"
rc=0
gh api "repos/$slug/commits/$head_sha/check-runs?check_name=ci-ok&per_page=100" > "$work/checks.json" 2> "$work/checks.err" || rc=$?
helper ci-ok "$work/checks.json" "$work/checks.err" "$rc" "$head_sha"
rc=0
gh api "repos/$slug/commits/$head_sha/check-runs?check_name=wheel&per_page=100" > "$work/wheels.json" 2> "$work/wheels.err" || rc=$?
wheel_run="$(helper ci-wheel "$work/wheels.json" "$work/wheels.err" "$rc" "$head_sha")"
rc=0
gh api "repos/$slug/check-runs/$wheel_run/annotations" > "$work/said.json" 2> "$work/said.err" || rc=$?
helper same-wheel "$work/said.json" "$work/said.err" "$rc" "$sha" "$name"

# The tag. A rerun after a failed push finds its own annotated tag already on the commit and pushes it
# again. A tag anywhere else, a lightweight one or one with another message stops here, and git tag -a never
# replaces one.
unmoved "right before the tag"
tag_type="$(git cat-file -t "refs/tags/$tag" 2>/dev/null || true)"
if [ -n "$tag_type" ]; then
  if [ "$tag_type" != tag ] || [ "$(git rev-parse "refs/tags/$tag^{commit}")" != "$head_sha" ]; then
    echo "fatal: tag '$tag' already exists and isn't this release's annotated tag on $head_sha; it is never replaced" >&2
    exit 1
  fi
  said="$(git for-each-ref --format='%(contents:subject)|%(contents:body)' "refs/tags/$tag")"
  [ "$said" = "gdocout $v|" ] || { echo "fatal: tag '$tag' already exists with another message than 'gdocout $v': ${said%|}. Delete it (git tag -d $tag) and run this again" >&2; exit 1; }
else
  git tag -a "$tag" -m "gdocout $v" "$head_sha"
fi
tagger="$(git for-each-ref --format='%(taggername)|%(taggeremail)' "refs/tags/$tag")"
tagger_name="${tagger%%|*}"; tagger_email="${tagger#*|}"; tagger_email="${tagger_email#<}"; tagger_email="${tagger_email%>}"
if [ "$tagger_name" != "$publisher" ] || [ "$tagger_email" != "$noreply" ]; then
  echo "the tag $tag must be by $publisher <$noreply>; it is by $tagger_name <$tagger_email>. Delete it (git tag -d $tag), fix the identity, and run this again" >&2
  exit 1
fi

# --atomic: main and the tag land together or not at all, so a refused tag can't leave main published
# without its release (the README installs the release's wheel).
git -c push.followTags=false push --atomic origin "$head_sha:refs/heads/main" "refs/tags/$tag"
there="$(git ls-remote origin "refs/tags/$tag")"
[ "${there%%[[:space:]]*}" = "$(git rev-parse "refs/tags/$tag")" ] || { echo "$tag did not reach GitHub; it answers: ${there:-nothing}" >&2; exit 1; }
echo "$tag is on GitHub"

# The release: draft, wheel, digest, publish. A rerun picks up wherever the last run stopped. The
# listing holds drafts, which the releases/tags endpoint never returns.
gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
st="$(helper state "$work/releases.json" "$tag" "$sha" "$name")"
state="${st%% *}"; id="${st##* }"
[ "$state" != published ] || echo "$tag was already published: it keeps the notes it has, and $given was NOT applied"
if [ "$state" = missing ]; then
  gh release create "$tag" --repo "$slug" --verify-tag --draft --title "gdocout $v" \
    --notes-file "$notes"
  # GitHub's release listing can lag the create by a few seconds, so look again before giving up.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    gh api "repos/$slug/releases?per_page=100" > "$work/releases.json"
    st="$(helper state "$work/releases.json" "$tag" "$sha" "$name")"
    state="${st%% *}"; id="${st##* }"
    [ "$state" = missing ] || break
    sleep 3
  done
  [ "$state" = draft-empty ] || { echo "the $tag draft didn't appear on GitHub (state: $state)" >&2; exit 1; }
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
  [ "$verdict" = ok ] || { echo "GitHub hasn't given $name on the $tag draft a digest yet: run this again in a minute" >&2; exit 1; }
  # The title and notes again, and no pre-release: a draft from an earlier run, or one made by hand, may differ.
  gh release edit "$tag" --repo "$slug" --title "gdocout $v" --prerelease=false --notes-file "$notes" --draft=false
fi
gh api "repos/$slug/releases/$id" > "$work/published.json"
helper check "$work/published.json" "$tag" "$sha" "$name" published > /dev/null
echo "$tag is published as an immutable release, with $name at sha256:$sha"

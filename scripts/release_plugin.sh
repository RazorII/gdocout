# shellcheck shell=bash disable=SC2034,SC2154
# What is gdocout's own in its release: settings, then gates.
# scripts/release.sh, which is the same file in every plugin, reads this and says what each name means. It wants all of
# them and no other: a misspelled or missing one stops the release before anything runs. In a gate, a command that
# fails stops the release. A gate can use $v $tag $title $slug $sha $py $work, stop "why" and strict (tests, strictly).
plugin=gdocout
repo_tests=(tests/test_release.py tests/test_release_master.py tests/test_plugin_folder.py tests/test_build_wheel.py tests/test_docs.py tests/test_workflows.py)
strict_env=(GDOCOUT_RELEASE_STRICT=1)           # a missing document or a left-over TBD marker fails instead of skipping
allowed_skip=""
bench_history=no                                # there is no benchmark here
github_ci=yes
github_wheel=yes
notes_file=yes

gate_environment() { nothing; }

gate_before_tests() { nothing; }

gate_after_tests() {
  # The whole offline suite. The live Google tests are CI's job, so skips are fine here.
  "$py" -m pytest -q -p no:cacheprovider
}

after_publish() { nothing; }

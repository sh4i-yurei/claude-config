#!/usr/bin/env bats
load helper

setup() {
  setup_isolation
  script_path="$REPO_ROOT/tools/workflow/upstream-hooks/pre-push"
  repo="$BATS_TEST_TMPDIR/repo"
  local author
  author="$(sed -n 's/^author = "\(.*\)"$/\1/p' "$REPO_ROOT/tools/workflow/workflow.toml")"
  export HOME="$BATS_TEST_TMPDIR/home" GIT_CONFIG_NOSYSTEM=1
  git init -q -b main "$repo"
  cd "$repo"
  git config user.name "${author% <*}"
  git config user.email "$(sed 's/.*<\(.*\)>/\1/' <<<"$author")"
  git commit -q --allow-empty -m base
  git update-ref refs/remotes/upstream/main HEAD
  git switch -q -c work
}

push_line() {
  printf 'refs/heads/work %s refs/heads/work %040d\n' "$(git rev-parse HEAD)" 0
}

@test "a clean push passes and prints the summary" {
  git commit -q --allow-empty -m 'Keep polling after a failed write'
  capture_case /usr/bin:/bin -- "$script_path" < <(push_line)
  [ "$CASE_STATUS" -eq 0 ]
  [ ! -s "$BATS_TEST_TMPDIR/stderr" ]
  assert_text "$BATS_TEST_TMPDIR/stdout" 'upstream check passed: 1 commits, 0 text files'$'\n'
}

@test "a push with a private path is refused and names the line" {
  printf 'cd /home/someone\n' >run.txt
  git add run.txt
  git commit -q -m 'Add a script'
  local sha
  sha="$(git rev-parse --short=7 HEAD)"
  capture_case /usr/bin:/bin -- "$script_path" < <(push_line)
  [ "$CASE_STATUS" -eq 1 ]
  [ ! -s "$BATS_TEST_TMPDIR/stderr" ]
  assert_text "$BATS_TEST_TMPDIR/stdout" "$sha run.txt:1 has a private path: \"/home/\"
hint: an added line passes only with values the rules allow or whole tokens already in upstream/main
upstream check failed: 1 problems in 1 commits"$'\n'
}

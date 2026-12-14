#!/usr/bin/env bash
# Commit data/state.db back to the repo after a pipeline run. Called by the workflow;
# exercised end to end by tests/test_commit_state.py against real local git repos.
#
# Guarantees:
#  - The database this run produced always wins. It is binary, so it is never merged:
#    we reset onto the newest remote branch and lay our copy on top.
#  - Code pushed while the run was going is kept (we build on origin, not on our checkout).
#  - The file is compacted with the *newest* code before pushing, and never pushed if it is
#    over STATE_MAX_BYTES (GitHub hard-rejects files over 100 MB).
#  - A push that loses a race is retried.
#
# Env: BRANCH (main), REMOTE (origin), PYTHON (python), STATE_MAX_BYTES (95000000),
#      STATE_TMP (directory for the saved copy; defaults to RUNNER_TEMP or mktemp -d).
#
# Everything runs inside main() so bash parses the whole file before executing: `git reset`
# below can rewrite this very script on disk.
main() {
  set -u
  local branch="${BRANCH:-main}" remote="${REMOTE:-origin}" py="${PYTHON:-python}"
  local max="${STATE_MAX_BYTES:-95000000}"
  local tmp="${STATE_TMP:-${RUNNER_TEMP:-$(mktemp -d)}}"
  local db="data/state.db" saved="$tmp/state.db.run" attempt size

  if [ ! -f "$db" ]; then echo "no $db; nothing to commit"; return 0; fi
  cp "$db" "$saved" || return 1

  for attempt in 1 2 3; do
    git fetch -q "$remote" "$branch" || return 1
    git reset -q --hard "$remote/$branch" || return 1
    cp "$saved" "$db" || return 1
    "$py" -c "from internfinder import db; c = db.connect('$db'); db.compact(c); c.close()" \
      || { echo "::error::compaction failed"; return 1; }
    size=$(wc -c < "$db" | tr -d ' ')
    echo "state.db is $((size / 1048576)) MB ($size bytes)"
    if [ "$size" -gt "$max" ]; then
      echo "::error::state.db is $size bytes, over the $max limit even after compaction; not pushing"
      return 1
    fi
    git add "$db"
    if git diff --cached --quiet; then echo "state unchanged; nothing to commit"; return 0; fi
    git commit -q -m "chore(state): update state.db [skip ci]" || return 1
    if git push -q "$remote" "HEAD:$branch"; then echo "state pushed"; return 0; fi
    echo "push rejected (attempt $attempt); refetching and retrying"
  done
  echo "::error::could not push state after 3 attempts"
  return 1
}
main "$@"

#!/usr/bin/env bash
# git pushall: push `main` to GitHub, wait for its tests, then push the same commit to `Ahmad` on CodeCommit.
#
# The server runs whatever is on `Ahmad`, so untested code must not get there. The job `promote` in
# .github/workflows/pr.yml moves GitHub's branch `production` to a commit only after all its tests passed.
# Stopped or timed out? Run it again: it continues where it was.
set -euo pipefail

WAIT_SECONDS="${PUSHALL_WAIT:-900}"
POLL_SECONDS="${PUSHALL_POLL:-15}"

main() {
    local sha passed waited=0
    sha=$(git rev-parse main)
    git push origin "$sha:refs/heads/main"

    echo "Waiting for the GitHub tests of ${sha:0:7} (a few minutes) ..."
    while true; do
        passed=$(git ls-remote origin refs/heads/production | cut -f1) || passed=""     # network hiccup: try again
        [ "$passed" = "$sha" ] && break
        if [ "$waited" -ge "$WAIT_SECONDS" ]; then
            echo "NOT pushed to CodeCommit: the tests of ${sha:0:7} have not passed after $WAIT_SECONDS s." >&2
            echo "The server keeps its version. See the Actions tab on GitHub, then run git pushall again." >&2
            exit 1
        fi
        sleep "$POLL_SECONDS"
        waited=$((waited + POLL_SECONDS))
    done

    echo "Tests passed: pushing to CodeCommit"
    git push codecommit "$sha:refs/heads/Ahmad"
}

main "$@"

#!/usr/bin/env bash
# Weekly unattended pipeline run (cron). See deploy/README.md.
#
#   deploy/run_weekly.sh                  update the code, then a live run of steps 1-45 (validate only)
#   deploy/run_weekly.sh --from-step 12   resume a stopped run at step 12, without updating the code
#   deploy/run_weekly.sh --dry-run        same path, but nothing is written to the database
#
# Settings (.env): PIPELINE_DB (required), PIPELINE_AUTO_UPDATE=1 (servers only).
# Everything is logged to Pipeline/logs/cron_<timestamp>.log. Exit code: 0 only when all went well.
set -euo pipefail

LAST_STEP=45            # 46-47 publish to `metadata`: done by hand after reading the report
BRANCH=Ahmad            # on CodeCommit; deploy/push_all.sh (git pushall) pushes only tested commits to it

setting() {             # value of $1: the environment first, then .env
    local value="${!1:-}"
    if [ -z "$value" ] && [ -f .env ]; then
        value=$(sed -n "s/^[[:space:]]*$1=//p" .env | tail -n 1 | tr -d "\"'\r" | sed 's/[[:space:]]*$//')
    fi
    printf '%s' "$value"
}

fail() {                # failures before step 1; the runner writes its own error files
    echo "FAILED: $1"
    printf 'STEP     before step 1 (%s)\nRESULT   FAILED, %s\nREASON   %s\nFULL LOG %s\n' \
        "deploy/run_weekly.sh" "$(date '+%F %T')" "$1" "$LOG" > "$LOGS/LAST_FAILURE.txt"
    echo "pipeline FAILED before step 1: $1 (log: $LOG)" >&3
    exit 1
}

update_code() {
    if git symbolic-ref -q HEAD > /dev/null; then
        fail "PIPELINE_AUTO_UPDATE=1 but this checkout is on a branch. The update discards local edits, so it only runs on a detached checkout: git checkout --detach origin/$BRANCH"
    fi
    git fetch --quiet origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" \
        || fail "could not fetch '$BRANCH' from CodeCommit (network, or the SSH key)"
    # --force resets tracked files that steps rewrite; ignored files (.env, data/, logs) stay.
    git checkout --quiet --force --detach "origin/$BRANCH" || fail "could not check out origin/$BRANCH"

    local stamp="$LOGS/.requirements.sha256" now
    now=$(sha256sum requirements.txt)
    if [ "$now" != "$(cat "$stamp" 2> /dev/null || true)" ]; then
        echo "requirements.txt changed: installing"
        "$PY" -m pip install --quiet -r requirements.txt || fail "pip install failed (see the log)"
        "$PY" -m playwright install chromium || fail "playwright install chromium failed (see the log)"
        echo "$now" > "$stamp"
    fi
}

main() {
    local from="" dry=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --from-step)
                from="${2:-}"
                [[ "$from" =~ ^[0-9]+$ ]] || { echo "--from-step needs a step number" >&2; exit 2; }
                shift 2 ;;
            --dry-run) dry=1; shift ;;
            *) echo "unknown option: $1 (use --from-step N or --dry-run)" >&2; exit 2 ;;
        esac
    done

    ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
    cd "$ROOT"
    LOGS="$ROOT/Pipeline/logs"
    mkdir -p "$LOGS"
    LOG="$LOGS/cron_$(date +%Y%m%d_%H%M%S).log"
    exec 3>&2                               # cron mails what goes here, if MAILTO is set
    if [ -t 1 ]; then exec > >(tee -a "$LOG") 2>&1; else exec >> "$LOG" 2>&1; fi
    echo "=== $(date '+%F %T') run_weekly.sh from=${from:-1} dry-run=$dry"

    exec 9> "$LOGS/.run.lock"
    if ! flock -n 9; then                   # LAST_FAILURE.txt belongs to the run in progress
        echo "SKIPPED: another pipeline run is still going (lock $LOGS/.run.lock)"
        echo "pipeline run SKIPPED: another run is still going (log: $LOG)" >&3
        exit 1
    fi

    PY=$(setting PIPELINE_PYTHON); PY=${PY:-$ROOT/.venv/bin/python}
    [ -x "$PY" ] || fail "no Python at $PY: create the venv (deploy/README.md) or set PIPELINE_PYTHON"
    export GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -o BatchMode=yes}"   # never wait for input

    if [ -n "$from" ]; then
        echo "Resuming at step $from: code not updated (later steps read files the earlier steps wrote)"
    elif [ "$(setting PIPELINE_AUTO_UPDATE)" = 1 ]; then
        update_code
    else
        echo "PIPELINE_AUTO_UPDATE is not 1: code not updated"
    fi
    echo "Code: $(git log -1 --format='%h %cd %s' --date=short 2> /dev/null || echo unknown)"

    local db check=(--from-step "${from:-1}") args=(--run --from-step "${from:-1}" --to-step "$LAST_STEP")
    db=$(setting PIPELINE_DB)
    [ -n "$db" ] || fail "PIPELINE_DB is not set in .env (the name of the database this job may write to)"
    if [ "$dry" = 1 ]; then
        check+=(--dry-run); args+=(--keep-going)
    else
        args+=(--live --confirm-db "$db")
    fi

    local problems
    if ! problems=$("$PY" deploy/preflight.py "${check[@]}" 2>&1); then
        echo "$problems"
        fail "preflight: $(grep '^PROBLEM' <<< "$problems" | sed 's/^PROBLEM *//' | paste -sd '|' | sed 's/|/ | /g' || true)"
    fi
    echo "$problems"

    local rc=0
    PIPELINE_RESUME_CMD="$ROOT/deploy/run_weekly.sh" "$PY" Pipeline/run_pipeline.py "${args[@]}" || rc=$?

    find "$LOGS" -maxdepth 1 -mtime "+${PIPELINE_LOG_DAYS:-90}" \
        \( -name 'run_*.log' -o -name 'report_*.md' -o -name 'cron_*.log' -o -name 'steps_*' \) -exec rm -rf {} +

    echo "=== $(date '+%F %T') finished, exit code $rc"
    if [ "$rc" != 0 ]; then
        echo "pipeline FAILED: see $LOGS/LAST_FAILURE.txt (log: $LOG)" >&3
    fi
    exit "$rc"
}

main "$@"     # everything is in functions: bash has read it all before the update replaces this file

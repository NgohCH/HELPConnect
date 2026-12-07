#!/usr/bin/env bash
# T-010 / F-08 local synthetic administrator rehearsal.
set +x
set -euo pipefail


fail() {
    printf 'FAIL: %s\n' "$1" >&2
    exit 1
}

confirm() {
    local answer
    printf '%s [y/N] ' "$1"
    if ! IFS= read -r -s answer; then
        printf '\n'
        return 1
    fi
    printf '\n'
    answer=${answer%$'\r'}
    [[ $answer == y || $answer == Y ]]
}

usage() {
    printf '%s\n' 'Usage: bash scripts/admin_setup_wizard.sh [--preflight|--dry-run|--verify|--help]' \
        '       bash scripts/admin_setup_wizard.sh --cleanup <run-id>' \
        'With no option, follow the interactive administrator walkthrough.'
}

configure_local_docker() {
    local os
    os=$(uname -s 2>/dev/null) || return 1
    unset DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
    case "$os" in
        Linux|Darwin)
            export DOCKER_HOST=unix:///var/run/docker.sock
            test_path='integration_tests:.'
            ;;
        MINGW*|MSYS*)
            export DOCKER_HOST=npipe:////./pipe/docker_engine
            # Keep Docker filters and the Linux mount path unchanged in Git Bash.
            export MSYS2_ARG_CONV_EXCL="*"
            test_path='integration_tests;.'
            ;;
        *) return 1 ;;
    esac

}

bounded_docker() {
    "$python" -IB scripts/wizard_docker.py cli "$@"
}

select_python() {
    local candidate
    python=''
    for candidate in python3 python; do
        if "$candidate" -IB -c 'import sys; sys.exit(sys.version_info[:2] < (3, 13))' >/dev/null 2>&1; then
            python=$candidate
            break
        fi
    done
    [[ -n $python ]]
}

preflight() {
    local status
    command -v git >/dev/null 2>&1 || fail 'Git is required.'
    command -v docker >/dev/null 2>&1 || fail 'Docker is required.'
    select_python || fail 'Python 3.13 or later is required.'

    configure_local_docker || fail 'A supported local Docker socket and Bash platform are required.'
    revision=$(git rev-parse --verify HEAD 2>/dev/null) || fail 'No checked-out Git revision.'
    [[ $revision =~ ^[0-9a-f]{40}$ ]] || fail 'Unable to identify the checked-out revision.'
    status=$(git --no-optional-locks -c core.fsmonitor=false status --porcelain=v1 --untracked-files=all 2>/dev/null) \
        || fail 'Unable to check the worktree.'
    [[ -z $status ]] || fail 'Use a clean checkout of the reviewed revision.'
    [[ -r db/migrations/001_case_ledger.sql && -r integration_tests/test_t009_readiness.py ]] \
        || fail 'The synthetic ledger and readiness checks are missing.'
    bounded_docker version --format '{{.Server.Version}}' >/dev/null 2>&1 || fail 'The local Docker engine is unavailable.'
    bounded_docker compose version --short >/dev/null 2>&1 || fail 'Docker Compose is unavailable.'
    image=$(bounded_docker image inspect --format '{{.Id}}' postgres:16 2>/dev/null) \
        || fail 'The approved PostgreSQL 16 image must already be cached.'
    [[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || fail 'Unable to identify the cached PostgreSQL image.'
    printf 'Revision: %s\nPASS: read-only preflight\n' "$revision"
}

show_plan() {
    printf '%s\n' 'Dry run' \
        '  Verification would create one disposable, network-isolated PostgreSQL 16 fixture.' \
        '  The ordinary synthetic case API would verify liveness, readiness and a committed case and outbox event.' \
        '  The approved secret store is handled separately by the operator. The synthetic fixture needs no credentials.' \
        '  The rollback check would reverse and reapply the readiness migration on the disposable ledger.' \
        '  Final rollback would remove only the container owned by this run. Its temporary storage creates no volumes.' \
        '  The affected T-005 replay workflows stay disabled. No production or live-provider operations are included.'
}

engine_op() {
    local remaining=4
    if [[ -n ${cleanup_deadline:-} ]]; then
        remaining=$((cleanup_deadline - SECONDS))
        ((remaining > 0)) || return 1
    fi
    "$python" -IB scripts/wizard_docker.py "$remaining" "$1" "${engine:-}" "$run_id" "${2:-}" 2>/dev/null
}

receipt_path() {
    receipt=".evidence-local/t010-cleanup/$run_id"
    [[ ! -L .evidence-local && ! -L .evidence-local/t010-cleanup && ! -L $receipt ]]
}

record_run() (
    umask 077
    mkdir -p -- .evidence-local/t010-cleanup &&
        mkdir -- "$receipt" &&
        printf '%s\n' "$engine" > "$receipt/engine"
)

mark_settled() {
    [[ ! -L $receipt/settled ]] || return 1
    mkdir -- "$receipt/settled" 2>/dev/null || [[ -d $receipt/settled ]]
}

cleanup_pending() {
    printf 'Cleanup pending for run %s. %s\nRetry with --cleanup %s in this checkout.\n' \
        "$run_id" "$1" "$run_id" >&2
    return 1
}

confirm_absence() {
    local owned attempt settled removal_attempted=false
    if ! receipt_path || [[ ! -f $receipt/engine || -L $receipt/engine ]] ||
        ! IFS= read -r engine < "$receipt/engine"; then
        cleanup_pending 'Cannot verify the original local Docker engine and run receipt.'
        return 1
    fi
    for ((attempt=0; attempt<=5; attempt++)); do
        # Another retry can record settlement while Docker answers this lookup.
        settled=false
        if [[ -d $receipt/settled && ! -L $receipt/settled ]]; then settled=true; fi
        if ! owned=$(engine_op list); then
            cleanup_pending 'Docker could not list fixtures with the exact run label.'
            return 1
        fi
        if [[ -n $owned && $removal_attempted == false ]]; then
            if ! engine_op inspect "$owned" >/dev/null || ! mark_settled; then
                cleanup_pending 'Cannot verify fixture ownership or record the settled create.'
                return 1
            fi
            # A visible, verified fixture resolves the run's single create attempt.
            settled=true
            if ! engine_op remove "$owned" >/dev/null; then
                cleanup_pending 'Docker could not confirm the fixture removal request.'
                return 1
            fi
            removal_attempted=true
            if ! owned=$(engine_op list); then
                cleanup_pending 'Docker could not verify fixture removal.'
                return 1
            fi
        fi
        if [[ -z $owned && $settled == true ]]; then
            return 0
        fi
        if ((attempt < 5 && SECONDS < cleanup_deadline)); then sleep 1; fi
    done
    cleanup_pending 'Creation or fixture removal could not be confirmed.'
}

cleanup_run() {
    local cleanup_deadline=$((SECONDS + 12)) parent=$$ interrupted=false status=0 worker timer
    trap 'interrupted=true' INT TERM
    # Separate process groups let the caller cancel a blocked setup, adapter and
    # its descendants while retaining the original run ID in the parent shell.
    set -m
    # Reserve the final second for cancelling the worker and returning the retry message.
    ( set +m; command sleep "$((cleanup_deadline - SECONDS - 1))" && kill -TERM "$parent" ) >/dev/null 2>&1 &
    timer=$!
    (
        set +m
        if [[ ${1:-} == retry ]]; then
            cd -P -- "$(dirname -- "$0")/.." || exit 1
            configure_local_docker || exit 1
            select_python || exit 1
        fi
        confirm_absence
    ) >/dev/null 2>&1 &
    worker=$!
    if [[ $interrupted == false ]]; then wait "$worker" || status=$?; fi
    if [[ $interrupted == true ]]; then
        kill -KILL -- "-$worker" 2>/dev/null || :
        wait "$worker" 2>/dev/null || :
    fi
    kill -KILL -- "-$timer" 2>/dev/null || :
    wait "$timer" 2>/dev/null || :
    set +m
    if [[ $interrupted == true ]] || ((SECONDS >= cleanup_deadline)); then
        cleanup_pending 'Cleanup interrupted or its time budget expired.'
        return 1
    fi
    if ((status != 0)); then
        cleanup_pending 'Cannot confirm settled creation and absence on the original engine.'
        return 1
    fi
    printf 'PASS: rollback left no owned fixture for run %s\n' "$run_id"
}

rollback() {
    local result=$?
    trap - EXIT
    printf '%s\n' 'Stage 6/7: Rollback'
    cleanup_run || exit 1
    printf '%s\n' 'Stage 7/7: Evidence' \
        'Record this revision and stage results in the redacted administrator checklist.' \
        'A fresh administrator must sign their own walkthrough evidence.'
    exit "$result"
}

reject_before_create() {
    mark_settled || fail 'Unable to record that fixture creation was not attempted.'
    fail "$1"
}

verify() {
    local existing created owned attempt
    run_id=$("$python" -IB -c 'from uuid import uuid4; print(uuid4().hex)' 2>/dev/null) \
        || fail 'Unable to create a verification run identifier.'
    [[ $run_id =~ ^[0-9a-f]{32}$ ]] || fail 'Unable to identify the verification run.'
    printf 'Verification run: %s\n' "$run_id"
    engine=$(engine_op identity) && receipt_path && record_run 2>/dev/null \
        || fail 'Unable to record the local verification run.'
    trap rollback EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    existing=$(engine_op name) \
        || reject_before_create 'Unable to check whether the fixture name is available.'
    [[ -z $existing ]] || reject_before_create 'The fixture name is already in use. Leave the existing container in place.'
    created=$(engine_op create "$image") || fail 'Unable to start the disposable PostgreSQL fixture.'
    if [[ $created == not-dispatched ]]; then
        reject_before_create 'Unable to start the disposable PostgreSQL fixture: engine changed before dispatch.'
    fi
    [[ $created =~ ^[0-9a-f]{64}$ ]] || fail 'Unable to identify the disposable fixture.'
    mark_settled || fail 'Unable to record the settled create.'
    engine_op start "$created" >/dev/null || fail 'Unable to start the disposable PostgreSQL fixture.'
    owned=$(engine_op list) || fail 'Unable to verify fixture ownership.'
    [[ $owned == "$created" ]] && engine_op inspect "$created" >/dev/null \
        || fail 'The running fixture does not belong to this verification run.'

    for ((attempt=0; attempt<20; attempt++)); do
        if bounded_docker exec "$created" pg_isready -h 127.0.0.1 -U helpconnect_t004 -d helpconnect_t004 \
            >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    ((attempt < 20)) || fail 'The disposable PostgreSQL fixture did not become available.'
    bounded_docker exec -i "$created" psql -Xq -v ON_ERROR_STOP=1 -U helpconnect_t004 -d helpconnect_t004 \
        < db/migrations/001_case_ledger.sql >/dev/null 2>&1 || fail 'Unable to seed the synthetic ledger.'

    PYTHONPATH="$test_path" HELP_LEDGER_FIXTURE=helpconnect_t004 HELP_LEDGER_CONTAINER_ID="$created" \
        "$python" -B -m unittest test_t009_readiness \
        >/dev/null 2>&1 || fail 'Synthetic readiness, case persistence or migration rollback failed.'
    printf '%s\n' 'PASS: synthetic readiness and liveness' \
        'PASS: committed case and matching outbox event' \
        'PASS: readiness migration rollback preserved the synthetic ledger'
}

main() {
    if (($# > 1)); then
        if (($# != 2)) || [[ $1 != --cleanup || ! $2 =~ ^[0-9a-f]{32}$ ]]; then
            usage >&2
            return 2
        fi
    elif (($# == 1)); then
        case "$1" in
            --help) usage; return ;;
            --preflight|--dry-run|--verify) ;;
            *) usage >&2; return 2 ;;
        esac
    fi

    if (($# == 2)); then
        run_id=$2
        cleanup_run retry
        return
    fi
    cd -P -- "$(dirname -- "$0")/.." 2>/dev/null || fail 'Unable to open the wizard checkout.'
    if (($# == 0)); then
        printf '%s\n' 'Stage 1/7: Local synthetic scope'
        confirm 'Continue with a local synthetic rehearsal?' || fail 'The walkthrough was declined.'
    fi
    printf '%s\n' 'Stage 2/7: Read-only preflight'
    preflight
    case "${1-}" in
        --preflight) return ;;
        --dry-run) show_plan; return ;;
        --verify) printf '%s\n' 'Automated verification. Operator evidence requires the interactive walkthrough.' ;;
        *)
            confirm 'Does the displayed revision match the reviewed candidate SHA?' \
                || fail 'The reviewed revision was not confirmed.'
            printf '%s\n' 'Stage 3/7: Dry-run plan'
            show_plan
            printf '%s\n' 'Stage 4/7: Secure credential handoff' \
                'Open the approved secret store through the usual secure channel at your organisation, outside this terminal.' \
                'The local synthetic run needs no secret values. Enter no credentials here or in evidence.'
            confirm 'Have you verified the approved handoff route outside this terminal?' \
                || fail 'The secure handoff was not confirmed.'
            confirm 'Start disposable synthetic verification?' || fail 'Synthetic verification was declined.'
            ;;
    esac
    printf '%s\n' 'Stage 5/7: Synthetic verification'
    verify
}

main "$@"

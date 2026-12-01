# Usage: . "$(runpodkit bash-lib)"
# rp_get ID: pod JSON; missing pod returns 0, other failures return 1.
# rp_state: stdin JSON to state (NOTFOUND on failure); always returns 0.
# rp_ssh: stdin JSON to "ip port" or nothing; always returns 0.
# rp_action ID start|stop|restart: pod JSON; returns the CLI status.
# rp_delete ID: HTTP code; returns the CLI status.
# rp_wait_ssh ID [TIMEOUT]: endpoint, default 320 s; failures return 1.
# Missing required arguments and invalid actions return 2 with stderr.
# The key comes from non-empty $RP, else $RUNPOD_API_KEY; CLI subshell environment only, never argv.
# RUNPODKIT_CLI overrides the CLI command (default runpodkit); shell functions are supported.
# A non-exported RUNPOD_API_URL is forwarded too.

# Keep exports and function-CLI side effects out of the sourcing shell.
_rpk_cli() (
    local key="${RP:-${RUNPOD_API_KEY:-}}"
    RUNPOD_API_KEY=$key
    export RUNPOD_API_KEY
    if [ -n "${RUNPOD_API_URL:-}" ]; then
        export RUNPOD_API_URL
    fi
    "${RUNPODKIT_CLI:-runpodkit}" "$@"
)

# Preserve the old curl convention for a missing pod.
rp_get() {
    local status=0
    if [ -z "${1:-}" ]; then
        printf '%s\n' 'rp_get: ID is required' >&2
        return 2
    fi
    _rpk_cli get "$1" || status=$?
    case "$status" in
        0|3) return 0 ;;
        *) return 1 ;;
    esac
}

# A broken or silent CLI still produces a usable state word.
rp_state() {
    local state
    if state=$(_rpk_cli state -) && [ -n "$state" ]; then
        printf '%s\n' "$state"
    else
        printf '%s\n' NOTFOUND
    fi
    return 0
}

# An unavailable endpoint is normal for a stopped or booting pod.
rp_ssh() {
    local endpoint
    if endpoint=$(_rpk_cli ssh -) && [ -n "$endpoint" ]; then
        printf '%s\n' "$endpoint"
    fi
    return 0
}

# Validate actions before calling the CLI.
rp_action() {
    local id="${1:-}" action="${2:-}"
    if [ -z "$id" ] || [ -z "$action" ]; then
        printf '%s\n' 'rp_action: ID and action are required' >&2
        return 2
    fi
    case "$action" in
        start|stop|restart) _rpk_cli "$action" "$id" ;;
        *) printf '%s\n' 'rp_action: action must be start, stop, or restart' >&2
           return 2 ;;
    esac
}

# Forward both the HTTP code and CLI status unchanged.
rp_delete() {
    if [ -z "${1:-}" ]; then
        printf '%s\n' 'rp_delete: ID is required' >&2
        return 2
    fi
    _rpk_cli delete "$1"
}

# Normalize timeout and other CLI failures to the legacy return code.
rp_wait_ssh() {
    if [ -z "${1:-}" ]; then
        printf '%s\n' 'rp_wait_ssh: ID is required' >&2
        return 2
    fi
    _rpk_cli wait-ssh "$1" --timeout "${2:-320}" || return 1
    return 0
}

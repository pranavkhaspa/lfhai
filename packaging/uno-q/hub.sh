#!/usr/bin/env bash
# Run an Arduino UNO Q as the lfhai hub (controller + gateway).
#
# The UNO Q is small and always-on, so it coordinates the cluster and serves
# the OpenAI-compatible gateway; Android phones and PCs join as workers over
# the LAN or a Tailscale tailnet.
#
#   hub.sh setup [--repo DIR | --wheel URL]   install lfhai into ~/.lfhai/venv
#   hub.sh start                              start controller + gateway
#   hub.sh stop                               stop them
#   hub.sh restart
#   hub.sh status                             health + cluster nodes
#   hub.sh token [--ttl-hours N] [--via lan|tailscale|HOST]
#   hub.sh url                                print LAN / Tailscale base URLs
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

LFHAI_ROOT="${LFHAI_ROOT:-$HOME/.lfhai}"
VENV="${LFHAI_ROOT}/venv"
BIN="${VENV}/bin/lfh"
DB="${LFHAI_DB:-${LFHAI_ROOT}/controller.db}"
LOG_DIR="${LFHAI_ROOT}/logs"
CTRL_PORT="${LFHAI_CONTROLLER_PORT:-8001}"
GW_PORT="${LFHAI_GATEWAY_PORT:-8000}"
LFHAI_VERSION="${LFHAI_VERSION:-0.1.6}"

mkdir -p "${LFHAI_ROOT}" "${LOG_DIR}"
export LFHAI_DB="${DB}"

log() { printf '[hub] %s\n' "$*"; }
die() { printf '[hub] error: %s\n' "$*" >&2; exit 1; }

lan_ip() {
    local ip=""
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
    if [[ -z "${ip}" ]]; then
        ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
    fi
    printf '%s' "${ip}"
}

tailscale_ip() {
    command -v tailscale >/dev/null 2>&1 || return 0
    tailscale ip -4 2>/dev/null | head -n1 || true
}

pick_host() {
    case "${1:-lan}" in
        lan)        lan_ip ;;
        tailscale)  tailscale_ip ;;
        *)          printf '%s' "$1" ;;
    esac
}

wait_http() {
    local url="$1" i
    for i in $(seq 1 60); do
        curl -fsS "${url}" >/dev/null 2>&1 && return 0
        sleep 0.25
    done
    return 1
}

is_running() {
    [[ -f "$1" ]] && kill -0 "$(cat "$1")" 2>/dev/null
}

cmd_setup() {
    local repo="${REPO_ROOT}" wheel=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --repo)  repo="$2"; shift 2 ;;
            --wheel) wheel="$2"; repo=""; shift 2 ;;
            *) die "unknown setup arg: $1" ;;
        esac
    done

    command -v python3 >/dev/null 2>&1 || die "python3 is required"
    log "creating venv at ${VENV}"
    rm -rf "${VENV}"
    python3 -m venv "${VENV}" 2>/dev/null || true

    # Debian images often ship without ensurepip/python3-venv. Fall back to a
    # pip-less venv plus a bootstrap get-pip.py so no sudo is needed.
    if [[ ! -x "${VENV}/bin/pip" ]]; then
        log "ensurepip unavailable; bootstrapping pip"
        rm -rf "${VENV}"
        python3 -m venv --without-pip "${VENV}"
        local gp="/tmp/lfhai-get-pip.py"
        if command -v curl >/dev/null 2>&1; then
            curl -fsSL https://bootstrap.pypa.io/get-pip.py -o "${gp}"
        elif command -v wget >/dev/null 2>&1; then
            wget -qO "${gp}" https://bootstrap.pypa.io/get-pip.py
        else
            die "need curl or wget to bootstrap pip (or install python3-venv)"
        fi
        "${VENV}/bin/python" "${gp}"
    fi

    if [[ -n "${wheel}" ]]; then
        log "installing wheel ${wheel}"
        "${VENV}/bin/pip" install --upgrade pip >/dev/null
        "${VENV}/bin/pip" install "${wheel}"
    elif [[ -n "${repo}" && -f "${repo}/pyproject.toml" ]]; then
        log "installing lfhai from ${repo}"
        "${VENV}/bin/pip" install --upgrade pip >/dev/null
        "${VENV}/bin/pip" install -e "${repo}"
    else
        log "no source checkout/wheel given; installing lfhai==${LFHAI_VERSION} from PyPI"
        "${VENV}/bin/pip" install --upgrade pip >/dev/null
        "${VENV}/bin/pip" install "lfhai==${LFHAI_VERSION}"
    fi

    mkdir -p "${HOME}/.local/bin"
    ln -sf "${BIN}" "${HOME}/.local/bin/lfh"

    log "installed: $("${BIN}" --version 2>/dev/null || echo lfh)"
    log "controller DB: ${DB}"
    log "next:  hub.sh start   then   hub.sh token"
}

cmd_start() {
    [[ -x "${BIN}" ]] || die "lfhai not installed; run: hub.sh setup"

    if is_running "${LFHAI_ROOT}/controller.pid"; then
        log "controller already running (pid $(cat "${LFHAI_ROOT}/controller.pid"))"
    else
        log "starting controller on 0.0.0.0:${CTRL_PORT} (db=${DB})"
        nohup "${BIN}" controller --db "${DB}" \
            > "${LOG_DIR}/controller.log" 2>&1 &
        echo $! > "${LFHAI_ROOT}/controller.pid"
    fi

    wait_http "http://127.0.0.1:${CTRL_PORT}/health" \
        || die "controller did not become healthy; see ${LOG_DIR}/controller.log"

    if is_running "${LFHAI_ROOT}/gateway.pid"; then
        log "gateway already running (pid $(cat "${LFHAI_ROOT}/gateway.pid"))"
    else
        log "starting gateway on 0.0.0.0:${GW_PORT}"
        nohup "${BIN}" gateway > "${LOG_DIR}/gateway.log" 2>&1 &
        echo $! > "${LFHAI_ROOT}/gateway.pid"
    fi

    wait_http "http://127.0.0.1:${GW_PORT}/health" \
        || die "gateway did not become healthy; see ${LOG_DIR}/gateway.log"

    log "hub is up:"
    cmd_url
}

cmd_stop() {
    local name pidfile pid
    for name in gateway controller; do
        pidfile="${LFHAI_ROOT}/${name}.pid"
        if [[ -f "${pidfile}" ]]; then
            pid="$(cat "${pidfile}")"
            if kill -0 "${pid}" 2>/dev/null; then
                log "stopping ${name} (pid ${pid})"
                kill "${pid}" 2>/dev/null || true
            fi
            rm -f "${pidfile}"
        fi
    done
}

cmd_restart() { cmd_stop; sleep 1; cmd_start; }

cmd_status() {
    local ctrl_ok="down" gw_ok="down"
    curl -fsS "http://127.0.0.1:${CTRL_PORT}/health" >/dev/null 2>&1 && ctrl_ok="up"
    curl -fsS "http://127.0.0.1:${GW_PORT}/health" >/dev/null 2>&1 && gw_ok="up"
    log "controller: ${ctrl_ok} (:${CTRL_PORT})"
    log "gateway:    ${gw_ok} (:${GW_PORT})"
    if [[ "${ctrl_ok}" == "up" ]] && [[ -x "${BIN}" ]]; then
        "${BIN}" -c "http://127.0.0.1:${CTRL_PORT}" status || true
    fi
}

cmd_token() {
    local ttl="1.0" via="lan"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --ttl-hours) ttl="$2"; shift 2 ;;
            --via)       via="$2"; shift 2 ;;
            *) die "unknown token arg: $1" ;;
        esac
    done
    local host
    host="$(pick_host "${via}")"
    [[ -n "${host}" ]] || die "could not detect a ${via} address; pass --via HOST"
    "${BIN}" token --db "${DB}" create --ttl-hours "${ttl}" --host "${host}"
}

cmd_url() {
    local lan ts
    lan="$(lan_ip)"
    ts="$(tailscale_ip)"
    if [[ -n "${lan}" ]]; then
        log "LAN       gateway http://${lan}:${GW_PORT}  controller http://${lan}:${CTRL_PORT}"
    fi
    if [[ -n "${ts}" ]]; then
        log "Tailscale gateway http://${ts}:${GW_PORT}  controller http://${ts}:${CTRL_PORT}"
    fi
    return 0
}

main() {
    local cmd="${1:-}"; shift || true
    case "${cmd}" in
        setup)   cmd_setup "$@" ;;
        start)   cmd_start ;;
        stop)    cmd_stop ;;
        restart) cmd_restart ;;
        status)  cmd_status ;;
        token)   cmd_token "$@" ;;
        url)     cmd_url ;;
        *) cat <<'EOF'
usage: hub.sh <command> [args]

  setup [--repo DIR | --wheel URL]   install lfhai on this UNO Q
  start | stop | restart             control controller + gateway
  status                             show health and cluster nodes
  token [--ttl-hours N] [--via lan|tailscale|HOST]
                                     mint a join token for a worker
  url                                print LAN / Tailscale base URLs
EOF
           exit 1 ;;
    esac
}

main "$@"

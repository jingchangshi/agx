#!/usr/bin/env bash
# Idempotent one-command setup for agx on headless Linux + agy CLI.
#
# Safe to re-run any number of times:
#   1. Checks Python 3.10+ & curl, runs offline regression tests (optional).
#   2. Builds and installs single-file ~/.local/bin/agx (0700 config dir).
#   3. Persists outbound proxy to ~/.config/agx/config.json (0600) if provided or detected.
#   4. Sets default model `carbon` + `effort=max` if not yet configured.
#   5. Installs & enables systemd --user keepalive timer (fallback: idempotent user crontab).
#   6. Configures machine-wide agy integration (MCP merge, global carbon-web agent,
#      global carbon-offload skill; never writes always_on rules under ~/.agents/rules/).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR="${PREFIX:-$HOME/.local/bin}"
CONFIG_DIR="${AGX_HOME:-${XDG_CONFIG_HOME:-$HOME/.config}/agx}"
AGX_BIN="${INSTALL_DIR}/agx"

PROXY_MODE="auto"
DO_BUILD=1
DO_TESTS=1
DO_KEEPALIVE=1
DO_AGY=1

usage() {
  cat <<'EOF'
Usage: ./scripts/setup_headless_linux.sh [OPTIONS]

Idempotent headless Linux setup for agx (build/install, proxy, keepalive timer, global agy MCP/agent/skill).

Options:
  --proxy <URL|auto|none>  Persist outbound proxy into config.json (default: auto = adopt env HTTPS_PROXY/ALL_PROXY if unset)
  --skip-tests             Skip offline unittest suite before installing
  --no-build               Skip ./build.sh if bin/agx already exists
  --no-keepalive           Skip systemd --user timer / crontab setup
  --no-agy                 Skip agy global MCP, carbon-web agent, and carbon-offload skill setup
  -h, --help               Show this help
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --proxy)
      if [ "$#" -lt 2 ]; then
        echo "setup_headless_linux.sh: --proxy requires a value" >&2
        exit 2
      fi
      PROXY_MODE="$2"
      shift 2
      ;;
    --proxy=*)
      PROXY_MODE="${1#*=}"
      shift
      ;;
    --skip-tests)
      DO_TESTS=0
      shift
      ;;
    --no-build)
      DO_BUILD=0
      shift
      ;;
    --no-keepalive)
      DO_KEEPALIVE=0
      shift
      ;;
    --no-agy)
      DO_AGY=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "setup_headless_linux.sh: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

log() {
  printf '[agx-setup] %s\n' "$*"
}

# 1. Prerequisites
if ! command -v python3 >/dev/null 2>&1; then
  echo "[agx-setup] ERROR: python3 (>= 3.10) is required." >&2
  exit 1
fi
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"[agx-setup] ERROR: Python 3.10+ required, found {sys.version.split()[0]}")
PY
if ! command -v curl >/dev/null 2>&1; then
  echo "[agx-setup] ERROR: curl is required." >&2
  exit 1
fi

# 2. Offline regression tests + build + install
if [ "${DO_TESTS}" -eq 1 ] && [ -d "${ROOT_DIR}/tests" ]; then
  log "Running offline regression test suite..."
  python3 -m unittest discover -s "${ROOT_DIR}/tests" -v
fi

if [ "${DO_BUILD}" -eq 1 ] || [ ! -x "${ROOT_DIR}/bin/agx" ]; then
  log "Building single-file executable..."
  "${ROOT_DIR}/build.sh"
fi

log "Installing ${AGX_BIN}..."
PREFIX="${INSTALL_DIR}" AGX_HOME="${CONFIG_DIR}" "${ROOT_DIR}/install.sh"

# 3. Persist proxy config (idempotent)
if [ "${PROXY_MODE}" != "none" ]; then
  if [ "${PROXY_MODE}" = "auto" ]; then
    HAS_CFG_PROXY="$(python3 - "${CONFIG_DIR}/config.json" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
if p.is_file():
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and str(d.get("proxy") or "").strip():
            print("1")
            raise SystemExit(0)
    except Exception:
        pass
print("0")
PY
)"
    ENV_PROXY="${HTTPS_PROXY:-${https_proxy:-${ALL_PROXY:-${all_proxy:-}}}}"
    if [ "${HAS_CFG_PROXY}" = "0" ] && [ -n "${ENV_PROXY}" ]; then
      log "Persisting detected environment proxy (${ENV_PROXY}) into ${CONFIG_DIR}/config.json..."
      AGX_HOME="${CONFIG_DIR}" "${AGX_BIN}" config --proxy "${ENV_PROXY}"
    fi
  else
    log "Persisting explicit proxy (${PROXY_MODE}) into ${CONFIG_DIR}/config.json..."
    AGX_HOME="${CONFIG_DIR}" "${AGX_BIN}" config --proxy "${PROXY_MODE}"
  fi
fi

# 4. Initialize default model/effort (carbon + max) only if unset
HAS_DEFAULTS="$(python3 - "${CONFIG_DIR}/session_state.json" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
if p.is_file():
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("defaults"), dict) and d["defaults"].get("model"):
            print("1")
            raise SystemExit(0)
    except Exception:
        pass
print("0")
PY
)"
if [ "${HAS_DEFAULTS}" = "0" ]; then
  log "Setting default model to 4 Carbon (effort=max)..."
  AGX_HOME="${CONFIG_DIR}" "${AGX_BIN}" use -m carbon -e max
fi

# 5. Keepalive timer (systemd --user preferred; crontab fallback)
if [ "${DO_KEEPALIVE}" -eq 1 ]; then
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    mkdir -p "${UNIT_DIR}"

    cat > "${UNIT_DIR}/agx-keepalive.service" <<EOF
[Unit]
Description=agx headless Google RotateCookies keepalive (oneshot)
After=network-online.target

[Service]
Type=oneshot
Environment=AGX_HOME=${CONFIG_DIR}
ExecStart=${AGX_BIN} keepalive --once
Nice=10
IOSchedulingClass=idle
EOF

    cat > "${UNIT_DIR}/agx-keepalive.timer" <<EOF
[Unit]
Description=Periodic agx RotateCookies keepalive timer

[Timer]
OnBootSec=5m
OnUnitActiveSec=18m
RandomizedDelaySec=120
Persistent=true
Unit=agx-keepalive.service

[Install]
WantedBy=timers.target
EOF

    log "Enabling systemd --user timer: agx-keepalive.timer..."
    systemctl --user daemon-reload
    systemctl --user enable --now agx-keepalive.timer

    if command -v loginctl >/dev/null 2>&1; then
      LINGER_STATE="$(loginctl show-user "${USER}" -p Linger 2>/dev/null || true)"
      if [ "${LINGER_STATE}" = "Linger=no" ]; then
        log "NOTE: loginctl reports Linger=no. To keep user timers active after SSH logout, ask admin or run: loginctl enable-linger \"${USER}\""
      fi
    fi
  elif command -v crontab >/dev/null 2>&1; then
    log "systemd --user unavailable; configuring idempotent user crontab keepalive..."
    CRON_LINE="*/18 * * * * AGX_HOME=\"${CONFIG_DIR}\" \"${AGX_BIN}\" keepalive --once >/dev/null 2>&1"
    EXISTING_CRON="$(crontab -l 2>/dev/null || true)"
    FILTERED_CRON="$(printf '%s\n' "${EXISTING_CRON}" | grep -v 'agx keepalive --once' || true)"
    {
      if [ -n "${FILTERED_CRON}" ]; then
        printf '%s\n' "${FILTERED_CRON}"
      fi
      printf '%s\n' "${CRON_LINE}"
    } | crontab -
  else
    log "WARNING: neither systemd --user nor crontab available; skipping background keepalive timer."
  fi
fi

# 6. Machine-wide agy integration (zero $HOME always_on rules pollution)
if [ "${DO_AGY}" -eq 1 ]; then
  if command -v agy >/dev/null 2>&1 || [ -d "${HOME}/.gemini" ]; then
    GEMINI_CFG_DIR="${HOME}/.gemini/config"
    MCP_CFG_FILE="${GEMINI_CFG_DIR}/mcp_config.json"
    GLOBAL_AGENT_DIR="${GEMINI_CFG_DIR}/agents"
    GLOBAL_SKILL_DIR="${GEMINI_CFG_DIR}/skills/carbon-offload"

    mkdir -p "${GEMINI_CFG_DIR}" "${GLOBAL_AGENT_DIR}" "${GLOBAL_SKILL_DIR}"

    log "Safely merging agx MCP server into ${MCP_CFG_FILE}..."
    python3 - "${MCP_CFG_FILE}" "${AGX_BIN}" <<'PY'
import json, pathlib, sys

cfg_path = pathlib.Path(sys.argv[1])
agx_bin = sys.argv[2]

data = {}
if cfg_path.is_file():
    raw = cfg_path.read_text(encoding="utf-8").strip()
    if raw:
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            data = loaded

servers = data.get("mcpServers")
if not isinstance(servers, dict):
    servers = {}
servers["agx"] = {"command": agx_bin, "args": ["mcp-serve"]}
data["mcpServers"] = servers

tmp = cfg_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
tmp.replace(cfg_path)
PY

    log "Installing machine-wide read-only subagent: ${GLOBAL_AGENT_DIR}/carbon-web.md..."
    if [ -f "${ROOT_DIR}/.agents/agents/carbon-web.md" ]; then
      cp "${ROOT_DIR}/.agents/agents/carbon-web.md" "${GLOBAL_AGENT_DIR}/carbon-web.md"
    else
      TMP_AGENT_DIR="$(mktemp -d)"
      trap 'rm -rf "${TMP_AGENT_DIR}"' EXIT
      "${AGX_BIN}" init-agy --dir "${TMP_AGENT_DIR}" >/dev/null
      cp "${TMP_AGENT_DIR}/.agents/agents/carbon-web.md" "${GLOBAL_AGENT_DIR}/carbon-web.md"
      rm -rf "${TMP_AGENT_DIR}"
      trap - EXIT
    fi

    log "Installing machine-wide on-demand skill: ${GLOBAL_SKILL_DIR}/SKILL.md..."
    cat > "${GLOBAL_SKILL_DIR}/SKILL.md" <<'EOF'
---
name: carbon-offload
description: On-demand workflow for delegating deep reasoning, architecture review, and complex debugging to Gemini 4 Carbon via the `carbon-web` subagent and `agx` MCP server.
---

# Carbon Offload Delegation Guide

Use this skill when a task requires deep architectural reasoning, complex bug root-cause analysis, or mathematical/algorithmic proof that benefits from offloading to Gemini 4 Carbon (`4 Carbon`) through the `agx` MCP server.

## Delegation Rules

1. **Delegate via `carbon-web` subagent**:
   - `carbon-web` is restricted to read-only local discovery tools (`view_file`, `list_dir`, `find_by_name`, `grep_search`) plus the 7 `agx` MCP tools.
   - `carbon-web` cannot edit local files or spawn nested subagents.
2. **Zero-Token Code Slicing (`context_files`)**:
   - Locate relevant files and exact line ranges locally first, then pass `context_files=["path/to/file.py:start-end"]` and `workspace_root` to `agx_task_start` / `agx_task_reply`.
   - Never copy-paste hundreds of lines of source code into `prompt`; never rely on `@file` syntax inside `prompt`.
3. **Async Long-Polling Pattern**:
   - Dispatch with `agx_task_start(..., wait_seconds=25)`.
   - While `status == "running"`, poll with `agx_task_status(task_id=..., wait_seconds=25)` until terminal (`completed`, `needs_input`, `needs_approval`, `failed`, or `cancelled`).
4. **Strict 154 Action Card Gate (`needs_approval`)**:
   - If `status == "needs_approval"`, NEVER pass `user_confirmed=true` autonomously.
   - Immediately report the verbatim card warning, risk summary, and options back to the coordinator/user for an explicit decision.
5. **Authentication Check**:
   - If `agx_auth_status` reports `logged_in: false`, stop and ask the user to refresh credentials via `agx login --from-stdin`.
EOF

    # Deduplicate if legacy ~/.agents/skills/carbon-offload/SKILL.md exists
    if [ -e "${HOME}/.agents/skills/carbon-offload/SKILL.md" ] && [ ! -L "${HOME}/.agents/skills/carbon-offload/SKILL.md" ]; then
      ln -sfn "${GLOBAL_SKILL_DIR}/SKILL.md" "${HOME}/.agents/skills/carbon-offload/SKILL.md"
    fi
  else
    log "agy CLI / ~/.gemini not detected; skipping agy integration (re-run anytime after installing agy)."
  fi
fi

# 7. Verification summary
log "=== Summary ==="
AGX_HOME="${CONFIG_DIR}" "${AGX_BIN}" config --show

if [ "${DO_KEEPALIVE}" -eq 1 ] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  log "Keepalive timer: $(systemctl --user is-enabled agx-keepalive.timer 2>/dev/null || true) / $(systemctl --user is-active agx-keepalive.timer 2>/dev/null || true)"
fi

if [ "${DO_AGY}" -eq 1 ] && command -v agy >/dev/null 2>&1; then
  agy mcp list || true
fi

if [ -s "${CONFIG_DIR}/cookie.txt" ]; then
  if [ -f "${CONFIG_DIR}/keepalive.log" ] && tail -n 5 "${CONFIG_DIR}/keepalive.log" | grep -q ' OK '; then
    log "Cookie present; recent keepalive log:"
    tail -n 3 "${CONFIG_DIR}/keepalive.log" 2>/dev/null || true
  else
    log "Cookie present; running initial keepalive check..."
    if AGX_HOME="${CONFIG_DIR}" "${AGX_BIN}" keepalive --once; then
      tail -n 2 "${CONFIG_DIR}/keepalive.log" 2>/dev/null || true
    else
      log "NOTE: immediate RotateCookies returned non-zero (may be Google rate-limit if recently rotated). Verify login with: ${AGX_BIN} status --verify"
    fi
  fi
else
  log "Next step (import cookie from Win11 Edge InPrivate -> DevTools -> Copy as cURL):"
  printf '  %s login --from-stdin && %s use -m carbon -e max && %s status\n' "${AGX_BIN}" "${AGX_BIN}" "${AGX_BIN}"
fi

#!/usr/bin/env bash
# Manage Ara's local self-hosted Laminar Docker/Podman Compose stack.
#
# Usage:
#   scripts/laminar-docker.sh up       # Generate 0600 secrets if absent and start Laminar
#   scripts/laminar-docker.sh down     # Stop Laminar containers (preserves volumes)
#   scripts/laminar-docker.sh status   # Show container status + local endpoint health
#   scripts/laminar-docker.sh logs     # Tail app-server and frontend logs
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="${REPO_ROOT}/docker/laminar/compose.yml"
CONFIG_DIR="${ARA_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/ara}"
ENV_FILE="${ARA_LAMINAR_ENV_FILE:-${CONFIG_DIR}/laminar.env}"

pick_compose() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    COMPOSE_CMD=(docker compose)
  elif command -v podman >/dev/null 2>&1 && podman compose version >/dev/null 2>&1; then
    COMPOSE_CMD=(podman compose)
  elif command -v podman-compose >/dev/null 2>&1; then
    COMPOSE_CMD=(podman-compose)
  else
    echo "ERROR: Neither 'docker compose' nor 'podman compose' is available." >&2
    exit 1
  fi
}

ensure_env_file() {
  mkdir -p "$(dirname "$ENV_FILE")"
  if [ -f "$ENV_FILE" ]; then
    return 0
  fi
  umask 077
  python3 - "$ENV_FILE" <<'PY'
import os, secrets, sys

env_path = sys.argv[1]
pg_pass = secrets.token_hex(16)
ch_pass = secrets.token_hex(16)
shared = secrets.token_hex(24)
aead = secrets.token_hex(32)       # exactly 32 bytes (64 hex chars)
nextauth = secrets.token_hex(24)

content = f"""# Auto-generated local secrets for Ara's self-hosted Laminar Docker stack.
POSTGRES_USER=postgres
POSTGRES_PASSWORD={pg_pass}
POSTGRES_DB=laminar

CLICKHOUSE_USER=ch_user
CLICKHOUSE_PASSWORD={ch_pass}
CLICKHOUSE_RO_USER=ch_user
CLICKHOUSE_RO_PASSWORD={ch_pass}

SHARED_SECRET_TOKEN={shared}
AEAD_SECRET_KEY={aead}
NEXTAUTH_SECRET={nextauth}
LAMINAR_TELEMETRY_DISABLED=true

FRONTEND_HOST_PORT=5667
APP_SERVER_HOST_PORT=8001
APP_SERVER_GRPC_HOST_PORT=8002
APP_SERVER_RT_HOST_PORT=8003
"""
with open(env_path, "w", encoding="utf-8") as f:
    f.write(content)
os.chmod(env_path, 0o600)
PY
  echo "Generated local Laminar secrets at $ENV_FILE (mode 0600)."
}

read_port() {
  local key="$1" default="$2"
  if [ -f "$ENV_FILE" ]; then
    local val
    val="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
    if [ -n "$val" ]; then
      printf '%s\n' "$val"
      return
    fi
  fi
  printf '%s\n' "$default"
}

CMD="${1:-status}"
shift || true
pick_compose

case "$CMD" in
  up)
    ensure_env_file
    chmod 0644 "${REPO_ROOT}/docker/laminar/"*.xml 2>/dev/null || true
    "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d "$@"
    UI_PORT="$(read_port FRONTEND_HOST_PORT 5667)"
    API_PORT="$(read_port APP_SERVER_HOST_PORT 8001)"
    echo ""
    echo "Laminar is starting:"
    echo "  UI:        http://127.0.0.1:${UI_PORT}"
    echo "  HTTP/OTLP: http://127.0.0.1:${API_PORT}  (/v1/traces, /v1/evals, /v1/sql/query)"
    echo ""
    echo "Create a project API key in the UI, then point Ara at it:"
    echo "  ARA_OTEL_ENABLED=true LMNR_BASE_URL=http://127.0.0.1:${API_PORT} ARA_OTEL_VIEWER_URL='http://127.0.0.1:${UI_PORT}/project/<project-id>' LMNR_PROJECT_API_KEY='<key>' uv run ara serve"
    ;;
  down)
    if [ -f "$ENV_FILE" ]; then
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down "$@"
    else
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" down "$@"
    fi
    ;;
  status)
    UI_PORT="$(read_port FRONTEND_HOST_PORT 5667)"
    API_PORT="$(read_port APP_SERVER_HOST_PORT 8001)"
    if [ -f "$ENV_FILE" ]; then
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps
    else
      echo "Laminar env file not initialized yet ($ENV_FILE). Run: make laminar-up"
    fi
    echo "--- Endpoint checks ---"
    curl -fsS -m 2 -o /dev/null "http://127.0.0.1:${UI_PORT}" && echo "UI  (http://127.0.0.1:${UI_PORT}): UP" || echo "UI  (http://127.0.0.1:${UI_PORT}): DOWN"
    curl -sS -m 2 -o /dev/null -w "API (http://127.0.0.1:${API_PORT}): HTTP %{http_code}\n" "http://127.0.0.1:${API_PORT}/health" || echo "API (http://127.0.0.1:${API_PORT}): DOWN"
    ;;
  logs)
    ensure_env_file
    if [ "$#" -eq 0 ]; then set -- app-server frontend; fi
    "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" logs -f --tail=100 "$@"
    ;;
  *)
    echo "Usage: $0 {up|down|status|logs}" >&2
    exit 2
    ;;
esac

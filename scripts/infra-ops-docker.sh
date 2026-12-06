#!/usr/bin/env bash
# Manage Ara's local NetBox + Kestra battle-test lab (Docker/Podman Compose).
#
# Usage:
#   scripts/infra-ops-docker.sh up       # Generate 0600 secrets if absent and start NetBox + Kestra
#   scripts/infra-ops-docker.sh seed     # Idempotently seed NetBox fixtures + Kestra flows/executions
#   scripts/infra-ops-docker.sh down     # Stop containers (preserves volumes)
#   scripts/infra-ops-docker.sh reset    # Stop containers and remove volumes
#   scripts/infra-ops-docker.sh status   # Show container status + local endpoint health
#   scripts/infra-ops-docker.sh logs     # Tail netbox and kestra logs
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="${REPO_ROOT}/docker/infra-ops/compose.yml"
CONFIG_DIR="${ARA_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/ara}"
ENV_FILE="${ARA_INFRA_OPS_ENV_FILE:-${CONFIG_DIR}/infra-ops.env}"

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
nb_db_pass = secrets.token_hex(16)
nb_redis_pass = secrets.token_hex(16)
nb_secret = secrets.token_urlsafe(48)
nb_admin_pass = f"NbLab{secrets.token_hex(8)}!"
nb_token = secrets.token_hex(20)  # 40 hex chars (NetBox API token length)
k_db_pass = secrets.token_hex(16)
# Kestra basic-auth requires >=8 chars with upper, lower, and digit.
k_pass = f"KestraLab{secrets.token_hex(6)}9"

content = f"""# Auto-generated local secrets for Ara's NetBox + Kestra battle-test lab.
NETBOX_DB_USER=netbox
NETBOX_DB_PASSWORD={nb_db_pass}
NETBOX_DB_NAME=netbox
NETBOX_REDIS_PASSWORD={nb_redis_pass}
NETBOX_SECRET_KEY={nb_secret}
NETBOX_SUPERUSER_NAME=admin
NETBOX_SUPERUSER_EMAIL=admin@infra.example
NETBOX_SUPERUSER_PASSWORD={nb_admin_pass}
NETBOX_API_TOKEN={nb_token}
NETBOX_HOST_PORT=8080

KESTRA_DB_USER=kestra
KESTRA_DB_PASSWORD={k_db_pass}
KESTRA_DB_NAME=kestra
KESTRA_USERNAME=admin@infra.example
KESTRA_PASSWORD={k_pass}
KESTRA_HOST_PORT=8081
"""
with open(env_path, "w", encoding="utf-8") as f:
    f.write(content)
os.chmod(env_path, 0o600)
PY
  echo "Generated local infra-ops lab secrets at $ENV_FILE (mode 0600)."
}

read_env_val() {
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
    "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d "$@"
    NB_PORT="$(read_env_val NETBOX_HOST_PORT 8080)"
    K_PORT="$(read_env_val KESTRA_HOST_PORT 8081)"
    echo ""
    echo "Infra-ops lab is starting:"
    echo "  NetBox: http://127.0.0.1:${NB_PORT}"
    echo "  Kestra: http://127.0.0.1:${K_PORT}"
    echo ""
    echo "Next: wait for migrations, then seed deterministic Phase 0 fixtures:"
    echo "  make infra-ops-seed"
    ;;
  seed)
    ensure_env_file
    ARA_INFRA_OPS_ENV_FILE="$ENV_FILE" uv run python "${REPO_ROOT}/docker/infra-ops/seed.py" "$@"
    ;;
  down)
    if [ -f "$ENV_FILE" ]; then
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down "$@"
    else
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" down "$@"
    fi
    ;;
  reset)
    if [ -f "$ENV_FILE" ]; then
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" down -v "$@"
    else
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" down -v "$@"
    fi
    ;;
  status)
    NB_PORT="$(read_env_val NETBOX_HOST_PORT 8080)"
    K_PORT="$(read_env_val KESTRA_HOST_PORT 8081)"
    if [ -f "$ENV_FILE" ]; then
      "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps
    else
      echo "Infra-ops env file not initialized yet ($ENV_FILE). Run: make infra-ops-up"
    fi
    echo "--- Endpoint checks ---"
    curl -sS -m 3 -o /dev/null -w "NetBox (http://127.0.0.1:${NB_PORT}): HTTP %{http_code}\n" "http://127.0.0.1:${NB_PORT}/api/status/" || echo "NetBox (http://127.0.0.1:${NB_PORT}): DOWN"
    curl -sS -m 3 -o /dev/null -w "Kestra (http://127.0.0.1:${K_PORT}): HTTP %{http_code}\n" "http://127.0.0.1:${K_PORT}/api/v1/configs" || echo "Kestra (http://127.0.0.1:${K_PORT}): DOWN"
    ;;
  logs)
    ensure_env_file
    if [ "$#" -eq 0 ]; then set -- netbox kestra; fi
    "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" --env-file "$ENV_FILE" logs -f --tail=100 "$@"
    ;;
  *)
    echo "Usage: $0 {up|seed|down|reset|status|logs}" >&2
    exit 2
    ;;
esac

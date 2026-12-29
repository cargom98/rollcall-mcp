#!/usr/bin/env bash
# Idempotent Cloudflare deploy for rollcall.
# Creates or reuses D1, applies migrations, generates keys only when missing
# (unless --rotate), stores them as Worker secrets, deploys, and writes keys
# to a 0600 file. Keys are never printed.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

ROTATE=0
for arg in "$@"; do
  case "$arg" in
    --rotate) ROTATE=1 ;;
    -h|--help)
      echo "Usage: ./deploy.sh [--rotate]"
      echo "Creates or reuses D1, migrates, sets CONNECTOR_KEY and ADMIN_KEY if needed, deploys."
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

WRANGLER=(npx wrangler)
CONFIG="$ROOT/wrangler.jsonc"
KEYS_DIR="${ROLLCALL_KEYS_DIR:-$HOME/.rollcall}"
KEYS_FILE="$KEYS_DIR/cloudflare-keys"
DB_NAME="rollcall"

umask 077
mkdir -p "$KEYS_DIR"
chmod 700 "$KEYS_DIR"

need() {
  command -v "$1" >/dev/null 2>&1 || { echo "Missing required command: $1" >&2; exit 1; }
}
need npx
need python3
need openssl

echo "Checking Wrangler authentication..."
if ! "${WRANGLER[@]}" whoami >/dev/null; then
  echo "Wrangler is not authenticated. Run: npx wrangler login" >&2
  exit 1
fi

echo "Creating or reusing D1 database '$DB_NAME'..."
LIST_JSON="$("${WRANGLER[@]}" d1 list --json)"
DB_ID="$(LIST_JSON="$LIST_JSON" python3 - <<'PY'
import json, os
rows = json.loads(os.environ["LIST_JSON"])
for row in rows:
    name = row.get("name") or row.get("database_name")
    if name == "rollcall":
        print(row.get("uuid") or row.get("database_id") or "")
        break
PY
)"

if [[ -z "$DB_ID" ]]; then
  CREATE_OUT="$("${WRANGLER[@]}" d1 create "$DB_NAME" --json || true)"
  if [[ -z "$CREATE_OUT" ]]; then
    CREATE_OUT="$("${WRANGLER[@]}" d1 create "$DB_NAME")"
  fi
  DB_ID="$(CREATE_OUT="$CREATE_OUT" python3 - <<'PY'
import json, os, re
text = os.environ["CREATE_OUT"]
try:
    data = json.loads(text)
    print(data.get("uuid") or data.get("database_id") or data.get("id") or "")
except Exception:
    match = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text)
    print(match.group(0) if match else "")
PY
)"
fi

if [[ -z "$DB_ID" ]]; then
  echo "Could not determine the D1 database id." >&2
  exit 1
fi

python3 - "$CONFIG" "$DB_ID" <<'PY'
import pathlib, re, sys
path = pathlib.Path(sys.argv[1])
db_id = sys.argv[2]
text = path.read_text()
updated = re.sub(r'"database_id":\s*"[^"]+"', f'"database_id": "{db_id}"', text, count=1)
path.write_text(updated)
PY

echo "Applying D1 migrations..."
"${WRANGLER[@]}" d1 migrations apply "$DB_NAME" --remote --force

secret_names() {
  "${WRANGLER[@]}" secret list --format json | python3 -c 'import json,sys; print(" ".join(item["name"] for item in json.load(sys.stdin)))'
}

EXISTING="$(secret_names || true)"
NEED_CONNECTOR=1
NEED_ADMIN=1
if [[ "$ROTATE" -eq 0 ]]; then
  [[ " $EXISTING " == *" CONNECTOR_KEY "* ]] && NEED_CONNECTOR=0
  [[ " $EXISTING " == *" ADMIN_KEY "* ]] && NEED_ADMIN=0
fi

generate_key() {
  local prefix="$1"
  echo "${prefix}$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')"
}

CONNECTOR_KEY=""
ADMIN_KEY=""
if [[ -f "$KEYS_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$KEYS_FILE"
fi

if [[ "$NEED_CONNECTOR" -eq 1 || -z "${CONNECTOR_KEY:-}" ]]; then
  CONNECTOR_KEY="$(generate_key "rc_conn_")"
  NEED_CONNECTOR=1
fi
if [[ "$NEED_ADMIN" -eq 1 || -z "${ADMIN_KEY:-}" ]]; then
  ADMIN_KEY="$(generate_key "rc_admin_")"
  NEED_ADMIN=1
fi
if [[ "$CONNECTOR_KEY" == "$ADMIN_KEY" ]]; then
  ADMIN_KEY="$(generate_key "rc_admin_")"
  NEED_ADMIN=1
fi

if [[ "$NEED_CONNECTOR" -eq 1 ]]; then
  printf '%s' "$CONNECTOR_KEY" | "${WRANGLER[@]}" secret put CONNECTOR_KEY >/dev/null
fi
if [[ "$NEED_ADMIN" -eq 1 ]]; then
  printf '%s' "$ADMIN_KEY" | "${WRANGLER[@]}" secret put ADMIN_KEY >/dev/null
fi

TMP_KEYS="$(mktemp "$KEYS_DIR/cloudflare-keys.XXXXXX")"
chmod 600 "$TMP_KEYS"
cat > "$TMP_KEYS" <<EOF
CONNECTOR_KEY=${CONNECTOR_KEY}
ADMIN_KEY=${ADMIN_KEY}
EOF
mv "$TMP_KEYS" "$KEYS_FILE"
chmod 600 "$KEYS_FILE"

echo "Deploying Worker..."
DEPLOY_OUT="$("${WRANGLER[@]}" deploy)"
WORKER_URL="$(printf '%s\n' "$DEPLOY_OUT" | python3 -c 'import re,sys; text=sys.stdin.read();
m=re.search(r"https://[a-zA-Z0-9._-]+\.workers\.dev", text)
print(m.group(0) if m else "")')"

echo "Deploy finished."
if [[ -n "$WORKER_URL" ]]; then
  echo "Worker URL: ${WORKER_URL}/mcp"
else
  echo "Worker URL: see the Wrangler deploy output above, then append /mcp"
fi
echo "Keys file (mode 0600): $KEYS_FILE"
echo "Keys were not printed. Copy them from that file into bot connector configs."

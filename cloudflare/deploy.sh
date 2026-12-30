#!/usr/bin/env bash
# Idempotent Cloudflare deploy for rollcall.
# Creates or reuses D1, applies migrations, generates keys only when missing
# (unless --rotate), stores them as Worker secrets, deploys, and writes keys
# to a 0600 file. Keys are never printed.
#
# Wrangler 4.177.0 (pinned in package.json) does not accept
# `wrangler d1 create --json`. Create without that flag, then read the uuid
# from `wrangler d1 list --json`. The tracked wrangler.jsonc is not rewritten;
# the real database id goes into gitignored wrangler.local.jsonc.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

ROTATE=0
for arg in "$@"; do
  case "$arg" in
    --rotate) ROTATE=1 ;;
    -h|--help)
      echo "Usage: ./deploy.sh [--rotate]"
      echo "Creates or reuses D1 and OAuth KV, migrates, sets secrets if needed, deploys."
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

WRANGLER=(npx wrangler)
CONFIG_SRC="$ROOT/wrangler.jsonc"
CONFIG_LOCAL="$ROOT/wrangler.local.jsonc"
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

wrangler_version="$("${WRANGLER[@]}" --version | tr -d '[:space:]')"
if [[ "$wrangler_version" != "4.177.0" ]]; then
  echo "This deploy script is verified against Wrangler 4.177.0; found ${wrangler_version}." >&2
  echo "Run npm install in cloudflare/ so npx uses the version pinned in package.json." >&2
  exit 1
fi

echo "Checking Wrangler authentication..."
if ! "${WRANGLER[@]}" whoami >/dev/null; then
  echo "Wrangler is not authenticated. Run: npx wrangler login" >&2
  echo "For headless deploys, set CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID." >&2
  exit 1
fi

lookup_db_id() {
  local list_json
  list_json="$("${WRANGLER[@]}" d1 list --json)"
  printf '%s' "$list_json" | python3 "$ROOT/scripts/d1-id.py"
}

echo "Creating or reusing D1 database '$DB_NAME'..."
DB_ID="$(lookup_db_id)"

if [[ -z "$DB_ID" ]]; then
  # Do not pass --json: Wrangler 4.177.0 rejects it as an unknown argument.
  # --update-config=false skips the prompt that would rewrite wrangler.jsonc.
  "${WRANGLER[@]}" d1 create "$DB_NAME" --update-config=false
  DB_ID="$(lookup_db_id)"
fi

if [[ -z "$DB_ID" ]]; then
  echo "Could not determine the D1 database id." >&2
  exit 1
fi

lookup_kv_id() {
  local list_json kv_err kv_status
  kv_err="$(mktemp)"
  set +e
  list_json="$("${WRANGLER[@]}" kv namespace list 2>"$kv_err")"
  kv_status=$?
  set -e
  if [[ "$kv_status" -ne 0 ]]; then
    echo "Could not list KV namespaces. ./deploy.sh needs Account · Workers KV Storage · Edit" >&2
    echo "to create or reuse the rollcall-oauth namespace used by workers-oauth-provider." >&2
    echo "Without that permission, wrangler kv namespace list fails with Authentication error code 10000." >&2
    if [[ -s "$kv_err" ]]; then
      echo "Wrangler said:" >&2
      cat "$kv_err" >&2
    fi
    rm -f "$kv_err"
    exit 1
  fi
  rm -f "$kv_err"
  if ! printf '%s' "$list_json" | python3 -c 'import json,sys; json.load(sys.stdin)' >/dev/null 2>&1; then
    echo "KV namespace list did not return JSON. Confirm the API token has Account · Workers KV Storage · Edit." >&2
    echo "wrangler kv namespace list output was not parsed, so deploy stopped before writing config." >&2
    exit 1
  fi
  printf '%s' "$list_json" | python3 "$ROOT/scripts/kv-id.py"
}

echo "Creating or reusing KV namespace 'rollcall-oauth'..."
KV_ID="$(lookup_kv_id)"
if [[ -z "$KV_ID" ]]; then
  "${WRANGLER[@]}" kv namespace create rollcall-oauth --update-config=false
  KV_ID="$(lookup_kv_id)"
fi
if [[ -z "$KV_ID" ]]; then
  echo "Could not determine the OAuth KV namespace id." >&2
  exit 1
fi

OWNER_LOGINS="${OWNER_GITHUB_LOGINS:-}"
if [[ -z "$OWNER_LOGINS" && -t 0 ]]; then
  read -r -p "GitHub logins allowed to authorize rollcall (comma-separated): " OWNER_LOGINS
fi
OVERRIDES="$(python3 -c 'import json,os; print(json.dumps({k: os.environ[k] for k in ("OWNER_GITHUB_LOGINS","OWNER_AUTH_MODE","ALLOW_STATIC_KEYS","STATIC_ADMIN_SCOPE","OWNER_EMAILS","ACCESS_TEAM_DOMAIN","ACCESS_AUD","ADMIN_AGENT_IDS","ADMIN_KEY_AGENT_ID","ADMIN_READ_KEY_AGENT_ID","REQUIRE_BOT_TOKENS") if os.environ.get(k)}))')"
if [[ -n "$OWNER_LOGINS" ]]; then
  OVERRIDES="$(OWNER_GITHUB_LOGINS="$OWNER_LOGINS" python3 -c 'import json,os,sys; data=json.loads(sys.argv[1]); data["OWNER_GITHUB_LOGINS"]=os.environ["OWNER_GITHUB_LOGINS"]; print(json.dumps(data))' "$OVERRIDES")"
fi

python3 "$ROOT/scripts/write-local-config.py" "$CONFIG_SRC" "$CONFIG_LOCAL" "$DB_ID" "$KV_ID" "$OVERRIDES"
WRANGLER+=(--config "$CONFIG_LOCAL")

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

if [[ " $EXISTING " != *" SESSION_SECRET "* || -z "${SESSION_SECRET:-}" || "$ROTATE" -eq 1 ]]; then
  if [[ "$ROTATE" -eq 1 || " $EXISTING " != *" SESSION_SECRET "* ]]; then
    SESSION_SECRET="$(generate_key "rc_sess_")"
    printf '%s' "$SESSION_SECRET" | "${WRANGLER[@]}" secret put SESSION_SECRET >/dev/null
  fi
fi

put_secret_from_env_or_prompt() {
  local name="$1"
  local value="${!name:-}"
  if [[ " $EXISTING " == *" $name "* && "$ROTATE" -eq 0 && -z "$value" ]]; then
    return 0
  fi
  if [[ -z "$value" && -t 0 ]]; then
    read -r -s -p "$name: " value
    echo >&2
  fi
  if [[ -z "$value" ]]; then
    echo "$name is not set. OAuth authorize stays unavailable until you run: printf '%s' \"\$$name\" | npx wrangler secret put $name --config wrangler.local.jsonc" >&2
    return 0
  fi
  printf '%s' "$value" | "${WRANGLER[@]}" secret put "$name" >/dev/null
}

put_secret_from_env_or_prompt GITHUB_CLIENT_ID
put_secret_from_env_or_prompt GITHUB_CLIENT_SECRET

if [[ -n "${ADMIN_READ_KEY:-}" ]]; then
  printf '%s' "$ADMIN_READ_KEY" | "${WRANGLER[@]}" secret put ADMIN_READ_KEY >/dev/null
fi

TMP_KEYS="$(mktemp "$KEYS_DIR/cloudflare-keys.XXXXXX")"
chmod 600 "$TMP_KEYS"
cat > "$TMP_KEYS" <<EOF
CONNECTOR_KEY=${CONNECTOR_KEY}
ADMIN_KEY=${ADMIN_KEY}
SESSION_SECRET=${SESSION_SECRET}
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
echo "Local Wrangler config (gitignored): $CONFIG_LOCAL"
echo "Keys were not printed. Copy them from that file into bot connector configs."

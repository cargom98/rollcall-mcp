#!/usr/bin/env bash
# Copy records from a local rollcall SQLite database into D1.
# Default source: /workspace/rollcall-data/rollcall.db
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

DB_PATH="${ROLLCALL_DB:-/workspace/rollcall-data/rollcall.db}"
TARGET="--remote"
DB_NAME="rollcall"
CONFIG_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --db) DB_PATH="$2"; shift 2 ;;
    --local) TARGET="--local"; shift ;;
    --remote) TARGET="--remote"; shift ;;
    -h|--help)
      echo "Usage: ./migrate.sh [--db PATH] [--local|--remote]"
      echo "Default PATH is /workspace/rollcall-data/rollcall.db (or ROLLCALL_DB)."
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "$DB_PATH" ]]; then
  echo "Local database not found: $DB_PATH" >&2
  exit 1
fi

if [[ "$TARGET" == "--remote" ]]; then
  if [[ -f "$ROOT/wrangler.local.jsonc" ]]; then
    CONFIG_ARGS=(--config "$ROOT/wrangler.local.jsonc")
  else
    echo "Remote migrate needs wrangler.local.jsonc. Run ./deploy.sh first." >&2
    exit 1
  fi
fi

umask 077
SQL_FILE="$(mktemp "$ROOT/.migrate-XXXXXX.sql")"
cleanup() { rm -f "$SQL_FILE"; }
trap cleanup EXIT

python3 - "$DB_PATH" "$SQL_FILE" <<'PY'
import json, sqlite3, sys
src, dest = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(src)
conn.row_factory = sqlite3.Row

def q(value):
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"

tables = [
    ("agents", "SELECT * FROM agents"),
    ("audit_log", "SELECT * FROM audit_log"),
    ("usage", "SELECT * FROM usage"),
    ("usage_outcomes", "SELECT * FROM usage_outcomes"),
    ("route_feedback", "SELECT * FROM route_feedback"),
    ("embedding_cache", "SELECT model, content_hash, vector, created_at FROM embedding_cache"),
    ("pending_agent_changes", "SELECT * FROM pending_agent_changes"),
    ("bot_claims", "SELECT * FROM bot_claims"),
]
# embedding vectors in the local DB are float32 blobs; D1 stores JSON arrays.
import array, base64

lines = ["PRAGMA foreign_keys = OFF;"]
for table, sql in tables:
    try:
        rows = list(conn.execute(sql))
    except sqlite3.Error:
        continue
    if not rows:
        continue
    cols = rows[0].keys()
    for row in rows:
        values = []
        for col in cols:
            value = row[col]
            if table == "embedding_cache" and col == "vector" and isinstance(value, (bytes, memoryview)):
                arr = array.array("f")
                arr.frombytes(bytes(value))
                value = json.dumps(list(arr))
            values.append(q(value))
        lines.append(
            f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({', '.join(values)});"
        )
lines.append("PRAGMA foreign_keys = ON;")
open(dest, "w", encoding="utf-8").write("\n".join(lines) + "\n")
print(f"Prepared import of records from {src}", file=sys.stderr)
PY

echo "Applying schema migrations to D1 ($TARGET)..."
npx wrangler d1 migrations apply "$DB_NAME" "$TARGET" --force "${CONFIG_ARGS[@]}"

echo "Importing records into D1..."
npx wrangler d1 execute "$DB_NAME" "$TARGET" --file "$SQL_FILE" --yes "${CONFIG_ARGS[@]}"

echo "Migration finished. Local admin keys were not copied; the Worker uses CONNECTOR_KEY and ADMIN_KEY secrets."

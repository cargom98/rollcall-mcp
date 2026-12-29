#!/usr/bin/env python3
"""Write gitignored wrangler.local.jsonc with real D1 and KV ids."""
from __future__ import annotations

import json
import pathlib
import re
import sys

src = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
db_id = sys.argv[3]
kv_id = sys.argv[4]
overrides = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}

text = src.read_text(encoding="utf-8")
text, db_count = re.subn(r'"database_id":\s*"[^"]+"', f'"database_id": "{db_id}"', text, count=1)
if db_count != 1:
    raise SystemExit("wrangler.jsonc is missing a database_id field")
text, kv_count = re.subn(
    r'("binding":\s*"OAUTH_KV",\s*"id":\s*")[^"]+(")',
    rf"\g<1>{kv_id}\2",
    text,
    count=1,
)
if kv_count != 1:
    raise SystemExit("wrangler.jsonc is missing the OAUTH_KV id field")

for key, value in overrides.items():
    pattern = rf'("{re.escape(key)}":\s*")[^"]*(")'
    text, count = re.subn(pattern, rf"\g<1>{value}\2", text, count=1)
    if count != 1:
        raise SystemExit(f"wrangler.jsonc is missing vars.{key}")

dest.write_text(text, encoding="utf-8")

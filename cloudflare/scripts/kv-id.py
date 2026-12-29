#!/usr/bin/env python3
"""Print the id of the KV namespace titled rollcall-oauth from `wrangler kv namespace list`."""
from __future__ import annotations

import json
import sys

rows = json.load(sys.stdin)
if isinstance(rows, dict):
    rows = rows.get("result") or rows.get("namespaces") or []
for row in rows:
    title = row.get("title") or row.get("name")
    if title == "rollcall-oauth":
        print(row.get("id") or "")
        break

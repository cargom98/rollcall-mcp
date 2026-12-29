#!/usr/bin/env python3
"""Print the uuid of the D1 database named rollcall from `wrangler d1 list --json`."""
from __future__ import annotations

import json
import sys

rows = json.load(sys.stdin)
if isinstance(rows, dict):
    rows = rows.get("result") or rows.get("databases") or []
for row in rows:
    name = row.get("name") or row.get("database_name")
    if name == "rollcall":
        print(row.get("uuid") or row.get("database_id") or row.get("id") or "")
        break

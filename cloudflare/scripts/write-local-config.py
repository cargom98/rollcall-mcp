#!/usr/bin/env python3
"""Write gitignored wrangler.local.jsonc with the real D1 database id."""
from __future__ import annotations

import pathlib
import re
import sys

src = pathlib.Path(sys.argv[1])
dest = pathlib.Path(sys.argv[2])
db_id = sys.argv[3]
text = src.read_text(encoding="utf-8")
updated, count = re.subn(r'"database_id":\s*"[^"]+"', f'"database_id": "{db_id}"', text, count=1)
if count != 1:
    raise SystemExit("wrangler.jsonc is missing a database_id field")
dest.write_text(updated, encoding="utf-8")

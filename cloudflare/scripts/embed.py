#!/usr/bin/env python3
"""Embed texts with the same local model as rollcall 0.3.0. Reads JSON list on stdin."""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("ROLLCALL_MODEL_DIR", "/workspace/rollcall-data/models")

from rollcall.embeddings import embed  # noqa: E402


def main() -> int:
    texts = json.load(sys.stdin)
    vectors = embed(texts)
    if vectors is None:
        print("embeddings unavailable", file=sys.stderr)
        return 1
    json.dump(vectors, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

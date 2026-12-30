"""Load and interpret the shared rollcall MCP contract fixture."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

CONTRACT_PATH = Path(__file__).resolve().parent / "contract" / "rollcall.yaml"


def load_contract(path: Path | None = None) -> dict[str, Any]:
    data = yaml.safe_load((path or CONTRACT_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AssertionError("Contract fixture must be a mapping.")
    return data


def lookup(data: Any, dotted: str) -> Any:
    current = data
    for part in dotted.split("."):
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise AssertionError(f"Cannot read {dotted} from {data!r}")
    return current


def resolve(value: Any, saved: dict[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        return saved[value[1:]]
    if isinstance(value, dict):
        return {k: resolve(v, saved) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, saved) for v in value]
    return value


def assert_expect(payload: Any, expect: dict[str, Any], saved: dict[str, Any], *, error: bool) -> None:
    if expect.get("error"):
        assert error, f"Expected an error, got {payload!r}"
        return
    assert not error, f"Unexpected error: {payload!r}"
    for key, wanted in expect.items():
        if key == "error":
            continue
        got = lookup(payload, key)
        assert got == resolve(wanted, saved), f"{key}: expected {resolve(wanted, saved)!r}, got {got!r}"

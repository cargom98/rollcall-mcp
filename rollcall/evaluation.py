"""Routing evaluation on fixture bots in a temporary database."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from . import embeddings
from .similarity import route
from .validation import RollcallError

DEFAULT_EVAL = Path(__file__).resolve().parent.parent / "evals" / "routing.yaml"


def load_eval(path: str | Path | None = None) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        raise RollcallError("rollcall eval needs PyYAML: pip install pyyaml.") from None
    chosen = Path(path) if path else DEFAULT_EVAL
    if not chosen.is_file():
        raise RollcallError("Evaluation file not found. Pass --file with the path to routing.yaml.")
    data = yaml.safe_load(chosen.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("fixtures"), list) or not isinstance(data.get("cases"), list):
        raise RollcallError("Evaluation file must contain fixtures and cases lists.")
    return data


def _fixture_id(index: int) -> str:
    return f"fixture-{index:02d}"


def build_fixture_store(data: dict[str, Any], directory: Path):
    from .storage import Store

    store = Store(directory / "eval" / "rollcall.db")
    names = {}
    for index, fixture in enumerate(data["fixtures"]):
        aid = _fixture_id(index)
        fields = {
            "name": fixture["name"],
            "purpose": fixture["purpose"],
            "owner": "Carlos Gomez",
            "section": fixture.get("section", "GM"),
        }
        for key in ("keywords", "example_requests", "does_not_handle"):
            if fixture.get(key):
                fields[key] = list(fixture[key])
        store.register(aid, fields)
        store.set_status(aid, "active")
        names[aid] = fixture["name"]
    return store, names


def _legacy_top(agents: list[dict[str, Any]], request: str) -> list[str]:
    return [m["agent_id"] for m in route(agents, request)]


def evaluate(path: str | Path | None = None) -> dict[str, Any]:
    data = load_eval(path)
    cases = data["cases"]
    with tempfile.TemporaryDirectory(prefix="rollcall-eval-") as tmp:
        directory = Path(tmp)
        os.chmod(directory, 0o700)
        store, names = build_fixture_store(data, directory)
        agents = store.list_agents()
        results: dict[str, Any] = {}
        modes = [("0.2.0 lexical", "legacy"), ("0.3.0 lexical", "lexical")]
        if embeddings.available():
            modes.append(("0.3.0 hybrid", "hybrid"))
        for label, mode in modes:
            positives = [c for c in cases if c.get("expected")]
            negatives = [c for c in cases if not c.get("expected")]
            top1 = top3 = 0
            predicted_none = correct_none = 0
            misses = []
            by_kind: dict[str, list[int]] = {}
            for case in cases:
                request = case["request"]
                expected = case.get("expected")
                if mode == "legacy":
                    ranked = [names[a] for a in _legacy_top(agents, request)]
                    none = not ranked
                else:
                    answer = store.who_handles(request, mode=mode)
                    ranked = [m["name"] for m in answer["matches"]]
                    none = answer["verdict"] == "no_match"
                if none:
                    predicted_none += 1
                    if not expected:
                        correct_none += 1
                if expected:
                    hit1 = bool(ranked) and ranked[0] == expected and not none
                    hit3 = expected in ranked[:3] and not none
                    top1 += hit1
                    top3 += hit3
                    kind = case.get("kind", "direct")
                    bucket = by_kind.setdefault(kind, [0, 0])
                    bucket[0] += hit1
                    bucket[1] += 1
                    if not hit1:
                        misses.append({"request": request, "expected": expected, "got": ranked[:1]})
                elif not none:
                    misses.append({"request": request, "expected": None, "got": ranked[:1]})
            results[label] = {
                "top1": top1 / len(positives) if positives else 0.0,
                "top3": top3 / len(positives) if positives else 0.0,
                "no_match_precision": (correct_none / predicted_none) if predicted_none else None,
                "no_match_recall": (
                    sum(1 for c in negatives) and correct_none / len(negatives)
                ) if negatives else None,
                "positives": len(positives),
                "negatives": len(negatives),
                "by_kind": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_kind.items())},
                "misses": misses,
            }
    return results


def format_results(results: dict[str, Any], verbose: bool = False) -> str:
    def pct(value):
        return "n/a" if value is None else f"{value:.1%}"

    lines = [
        f"{'mode':<16} {'top-1':>7} {'top-3':>7} {'no-match prec':>14} {'no-match recall':>16}  top-1 by kind",
    ]
    for label, r in results.items():
        kinds = ", ".join(f"{k} {v}" for k, v in r["by_kind"].items())
        lines.append(
            f"{label:<16} {pct(r['top1']):>7} {pct(r['top3']):>7} {pct(r['no_match_precision']):>14} "
            f"{pct(r['no_match_recall']):>16}  {kinds}"
        )
    first = next(iter(results.values()))
    lines.append(f"cases: {first['positives']} with an expected bot, {first['negatives']} no-match")
    if verbose:
        for label, r in results.items():
            lines.append(f"misses for {label}:")
            for m in r["misses"]:
                lines.append(f"  - {m['request']!r}: expected {m['expected']!r}, got {m['got']}")
    return "\n".join(lines)

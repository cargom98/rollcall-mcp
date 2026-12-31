"""Pre-creation overlap check. Reuses who_handles ranking and find_overlaps scoring."""
from __future__ import annotations

import math
import os
from typing import Any

from . import validation as v
from .matching import LEXICAL_STRONG_THRESHOLD, STRONG_THRESHOLD
from .similarity import overlaps, tokenize
from .validation import RollcallError

PROPOSED_ID = "__rollcall_proposed__"
DEFAULT_MERGE_OVERLAP = 0.50
DEFAULT_EXTEND_OVERLAP = 0.35
OVERLAP_FORMULA = "0.7 * purpose TF-IDF cosine + 0.3 * Jaccard of connectors and accounts"
MATCH_FORMULA = "0.20 * BM25 + 0.80 * semantic (who_handles hybrid); lexical BM25 when embeddings are unavailable"


def _env_unit(name: str, default: float | None) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value) or not 0 <= value <= 1:
        return default
    return value


def default_thresholds() -> dict[str, float | None]:
    return {
        "merge_overlap": _env_unit("ROLLCALL_CHECK_MERGE_OVERLAP", DEFAULT_MERGE_OVERLAP),
        "extend_overlap": _env_unit("ROLLCALL_CHECK_EXTEND_OVERLAP", DEFAULT_EXTEND_OVERLAP),
        "extend_match": _env_unit("ROLLCALL_CHECK_EXTEND_MATCH", None),
    }


def unit_interval(value: Any, field: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise RollcallError(f"{field}: must be a number from 0 to 1.")
    return float(value)


def string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise RollcallError(f"{field}: must be a list.")
    limit = v.ROUTING_LIMITS[field]
    if len(value) > limit:
        raise RollcallError(f"{field}: maximum is {limit} items.")
    items = [v.text(item, field) for item in value]
    result: list[str] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


def parse_proposal(
    name: Any,
    description: Any,
    handles: Any = None,
    does_not_handle: Any = None,
    merge_threshold: Any = None,
    extend_threshold: Any = None,
    match_threshold: Any = None,
) -> dict[str, Any]:
    parsed_name = v.text(name, "name")
    purpose = v.text(description, "description")
    if v.sentence_count(purpose) > 2:
        raise RollcallError("description: must be one or two sentences.")
    parsed_handles = [] if handles is None else string_list(handles, "handles")
    parsed_excludes = [] if does_not_handle is None else string_list(does_not_handle, "does_not_handle")
    defaults = default_thresholds()
    merge = defaults["merge_overlap"] if merge_threshold is None else unit_interval(merge_threshold, "merge_threshold")
    extend = defaults["extend_overlap"] if extend_threshold is None else unit_interval(extend_threshold, "extend_threshold")
    match = defaults["extend_match"] if match_threshold is None else unit_interval(match_threshold, "match_threshold")
    if extend > merge:
        raise RollcallError("extend_threshold: must be less than or equal to merge_threshold.")
    return {
        "name": parsed_name,
        "description": purpose,
        "handles": parsed_handles,
        "does_not_handle": parsed_excludes,
        "merge_overlap": merge,
        "extend_overlap": extend,
        "extend_match": match,
    }


def ranking_request(proposal: dict[str, Any]) -> str:
    parts = [proposal["name"], proposal["description"], *proposal["handles"]]
    text = " ".join(p for p in parts if p)
    limit = v.TEXT_LIMITS["request"]
    return text if len(text) <= limit else text[:limit]


def ranking_candidates(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Active and pending bots, with pending presented as active so rank() scores them."""
    candidates = []
    for agent in agents:
        if agent["status"] not in ("active", "pending"):
            continue
        copy = dict(agent)
        copy["status"] = "active"
        candidates.append(copy)
    return candidates


def proposed_record(proposal: dict[str, Any]) -> dict[str, Any]:
    return {
        "agent_id": PROPOSED_ID,
        "name": proposal["name"],
        "purpose": proposal["description"],
        "status": "pending",
        "connectors": [],
        "accounts": [],
        "example_requests": list(proposal["handles"]),
        "does_not_handle": list(proposal["does_not_handle"]),
        "keywords": [],
        "section": "",
    }


def overlap_against_proposed(
    agents: list[dict[str, Any]], proposal: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    included = [a for a in agents if a["status"] in ("pending", "active")]
    proposed = proposed_record(proposal)
    pairs = overlaps(included + [proposed], 0.0)
    by_id: dict[str, dict[str, Any]] = {}
    records = {a["agent_id"]: a for a in included}
    for pair in pairs:
        ids = {pair["agent_a"]["agent_id"], pair["agent_b"]["agent_id"]}
        if PROPOSED_ID not in ids:
            continue
        other_id = pair["agent_b"]["agent_id"] if pair["agent_a"]["agent_id"] == PROPOSED_ID else pair["agent_a"]["agent_id"]
        other = records[other_id]
        pair = dict(pair)
        pair["shared_terms"] = sorted(
            set(tokenize(proposed["purpose"] + " " + proposed["name"]))
            & set(tokenize(other["purpose"] + " " + other["name"]))
        )
        by_id[other_id] = pair
    # overlaps() omits a zero score. A missing pair means no shared purpose or access.
    for agent in included:
        if agent["agent_id"] in by_id:
            continue
        by_id[agent["agent_id"]] = {
            "score": 0.0,
            "purpose_similarity": 0.0,
            "access_jaccard": 0.0,
            "shared_connectors": [],
            "shared_accounts": [],
            "shared_terms": sorted(
                set(tokenize(proposed["purpose"] + " " + proposed["name"]))
                & set(tokenize(agent["purpose"] + " " + agent["name"]))
            ),
        }
    return by_id


def resolve_match_threshold(configured: float | None, matching: str) -> float:
    if configured is not None:
        return configured
    return STRONG_THRESHOLD if matching == "hybrid" else LEXICAL_STRONG_THRESHOLD


def recommend(
    matches: list[dict[str, Any]],
    *,
    merge_overlap: float,
    extend_overlap: float,
    extend_match: float,
) -> dict[str, Any]:
    merge_hits = [m for m in matches if m["overlap_score"] >= merge_overlap]
    if merge_hits:
        best = sorted(
            merge_hits,
            key=lambda m: (-m["overlap_score"], -m["match_score"], m["name"].casefold(), m["agent_id"]),
        )[0]
        return {
            "recommendation": "merge",
            "target_agent_id": best["agent_id"],
            "why": (
                f"{best['name']} already covers this job "
                f"(overlap {best['overlap_score']:.4f} >= merge threshold {merge_overlap:.2f}). "
                "Merge the proposal into that bot instead of creating a new one."
            ),
            "next_step": f"Do not create a new bot. Merge this proposal into agent {best['agent_id']} ({best['name']}).",
        }
    extend_hits = [
        m for m in matches
        if m["overlap_score"] >= extend_overlap or m["match_score"] >= extend_match
    ]
    if extend_hits:
        best = sorted(
            extend_hits,
            key=lambda m: (-m["match_score"], -m["overlap_score"], m["name"].casefold(), m["agent_id"]),
        )[0]
        return {
            "recommendation": "extend",
            "target_agent_id": best["agent_id"],
            "why": (
                f"{best['name']} is close enough to extend "
                f"(match {best['match_score']:.4f}, overlap {best['overlap_score']:.4f}; "
                f"extend when match >= {extend_match:.3f} or overlap >= {extend_overlap:.2f}). "
                "Add the new work to that bot's purpose, handles, or does_not_handle."
            ),
            "next_step": f"Do not create a new bot. Extend agent {best['agent_id']} ({best['name']}).",
        }
    return {
        "recommendation": "create",
        "target_agent_id": None,
        "why": (
            "No existing active or pending bot reached the extend or merge thresholds. "
            "Creating a new bot is reasonable after owner review."
        ),
        "next_step": "No existing bot covers this job. Ask Carlos before creating a new bot.",
    }


def assemble_matches(
    ranked: list[dict[str, Any]],
    extra_ranked: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    overlap_by_id: dict[str, dict[str, Any]],
    extend_overlap: float,
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for item in ranked + extra_ranked:
        aid = item["agent_id"]
        if aid in seen or aid not in records:
            continue
        seen.add(aid)
        agent = records[aid]
        overlap = overlap_by_id.get(aid, {
            "score": 0.0, "purpose_similarity": 0.0, "access_jaccard": 0.0,
            "shared_connectors": [], "shared_accounts": [], "shared_terms": [],
        })
        rows.append({
            "agent_id": aid,
            "name": agent["name"],
            "status": agent["status"],
            "purpose": " ".join(agent["purpose"].split()),
            "match_score": item.get("score", 0.0),
            "confidence": item.get("confidence"),
            "matched_terms": item.get("matched_terms", []),
            "reason": item.get("reason", ""),
            "overlap_score": overlap["score"],
            "purpose_similarity": overlap["purpose_similarity"],
            "access_jaccard": overlap["access_jaccard"],
            "shared_terms": overlap.get("shared_terms", []),
            "shared_connectors": overlap.get("shared_connectors", []),
            "shared_accounts": overlap.get("shared_accounts", []),
        })
    for aid, overlap in overlap_by_id.items():
        if aid in seen or overlap["score"] < extend_overlap:
            continue
        agent = records[aid]
        rows.append({
            "agent_id": aid,
            "name": agent["name"],
            "status": agent["status"],
            "purpose": " ".join(agent["purpose"].split()),
            "match_score": 0.0,
            "confidence": None,
            "matched_terms": [],
            "reason": "Listed because purpose overlap reached the extend threshold.",
            "overlap_score": overlap["score"],
            "purpose_similarity": overlap["purpose_similarity"],
            "access_jaccard": overlap["access_jaccard"],
            "shared_terms": overlap.get("shared_terms", []),
            "shared_connectors": overlap.get("shared_connectors", []),
            "shared_accounts": overlap.get("shared_accounts", []),
        })
    rows.sort(key=lambda m: (-m["match_score"], -m["overlap_score"], m["name"].casefold(), m["agent_id"]))
    return rows

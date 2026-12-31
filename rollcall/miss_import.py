"""Import confirmed routing misses into a reviewable eval candidate file."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import validation as v
from .evaluation import DEFAULT_EVAL, load_eval
from .validation import RollcallError

DEFAULT_CANDIDATES = DEFAULT_EVAL.with_name("routing.candidates.yaml")
REDACTED = "[redacted]"
BOT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])rc_(?:bot|claim)_[A-Za-z0-9_-]+", re.I)
TOKEN_CHUNK_RE = re.compile(r"[A-Za-z0-9_+/=.-]{16,}")


def normalize_request(request: str) -> str:
    return " ".join(request.split()).casefold()


def redact_request(text: str) -> str | None:
    """Strip token- or key-like spans from imported request text."""
    cleaned = " ".join(str(text).split())
    if not cleaned:
        return None
    for pattern in v.PREFIXES:
        cleaned = pattern.sub(REDACTED, cleaned)
    cleaned = BOT_TOKEN_RE.sub(REDACTED, cleaned)

    def replace_chunk(match: re.Match[str]) -> str:
        chunk = match.group(0)
        if chunk == REDACTED:
            return chunk
        if v.looks_like_secret(chunk):
            return REDACTED
        return chunk

    cleaned = TOKEN_CHUNK_RE.sub(replace_chunk, cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned or cleaned == REDACTED:
        return None
    remainder = cleaned.replace(REDACTED, " ")
    if v.looks_like_secret(cleaned) or (remainder.strip() and v.looks_like_secret(remainder)):
        return None
    if len(cleaned) > v.TEXT_LIMITS["request"]:
        cleaned = cleaned[: v.TEXT_LIMITS["request"]].rstrip()
    return cleaned or None


def confirmed_from_feedback(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A miss is confirmed when one bot said not_mine and exactly one other bot said mine."""
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        request = str(row.get("request") or "").strip()
        if not request:
            continue
        key = normalize_request(request)
        item = grouped.setdefault(
            key,
            {"request": request, "mine": {}, "not_mine": {}},
        )
        agent_id = str(row.get("agent_id") or "")
        name = str(row.get("name") or agent_id)
        outcome = row.get("outcome")
        if outcome == "mine":
            item["mine"][agent_id] = name
        elif outcome == "not_mine":
            item["not_mine"][agent_id] = name
    confirmed = []
    for item in grouped.values():
        if not item["not_mine"] or len(item["mine"]) != 1:
            continue
        expected_id, expected_name = next(iter(item["mine"].items()))
        if expected_id in item["not_mine"]:
            continue
        request = redact_request(item["request"])
        expected = redact_request(expected_name) if expected_name else None
        if not request or not expected:
            continue
        confirmed.append({
            "request": request,
            "expected": expected,
            "expected_agent_id": expected_id,
            "not_mine": [
                {"agent_id": aid, "name": name}
                for aid, name in sorted(item["not_mine"].items(), key=lambda pair: pair[1].casefold())
            ],
        })
    confirmed.sort(key=lambda row: (row["expected"].casefold(), row["request"].casefold()))
    return confirmed


def _yaml():
    try:
        import yaml
    except ImportError:
        raise RollcallError("rollcall eval needs PyYAML: pip install pyyaml.") from None
    return yaml


def _case_requests(cases: list[Any]) -> set[str]:
    found = set()
    for case in cases:
        if isinstance(case, dict) and case.get("request"):
            found.add(normalize_request(str(case["request"])))
    return found


def load_candidates(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"fixtures": [], "cases": []}
    data = _yaml().safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RollcallError("Candidate file must contain fixtures and cases lists.")
    fixtures = data.get("fixtures") if isinstance(data.get("fixtures"), list) else []
    cases = data.get("cases") if isinstance(data.get("cases"), list) else []
    return {"fixtures": fixtures, "cases": cases}


def dump_eval_yaml(data: dict[str, Any], header: str) -> str:
    body = _yaml().safe_dump(
        {"fixtures": data["fixtures"], "cases": data["cases"]},
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    return header.rstrip() + "\n\n" + body


CANDIDATE_HEADER = """# Candidate routing cases imported from confirmed routing misses.
# Review each case. Map expected to a fixture name from evals/routing.yaml when needed.
# Promote reviewed cases with: rollcall eval --promote-candidates
# CI scores evals/routing.yaml only. Import never edits routing.yaml.
"""


def confirmed_from_export(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("confirmed"), list):
            rows = payload["confirmed"]
        elif isinstance(payload.get("misses"), list):
            rows = payload["misses"]
        else:
            raise RollcallError("Export is missing a confirmed misses list.")
    else:
        raise RollcallError("Export must be a JSON object or list.")
    confirmed = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("request") or not row.get("expected"):
            continue
        request = redact_request(str(row["request"]))
        expected = redact_request(str(row["expected"]))
        if not request or not expected:
            continue
        confirmed.append({
            "request": request,
            "expected": expected,
            "expected_agent_id": row.get("expected_agent_id"),
            "not_mine": row.get("not_mine") or [],
        })
    return confirmed


def load_export_file(path: str | Path) -> list[dict[str, Any]]:
    chosen = Path(path)
    if not chosen.is_file():
        raise RollcallError("Export file not found.")
    try:
        payload = json.loads(chosen.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise RollcallError("Export file must be JSON.") from None
    return confirmed_from_export(payload)


def worker_admin_key() -> str:
    key = os.environ.get("ROLLCALL_WORKER_ADMIN_KEY") or os.environ.get("ROLLCALL_ADMIN_KEY")
    if not key:
        raise RollcallError(
            "Set ROLLCALL_WORKER_ADMIN_KEY or ROLLCALL_ADMIN_KEY to fetch misses from the Worker."
        )
    return key


def fetch_worker_export(origin: str, days: int | None = None) -> list[dict[str, Any]]:
    parsed = urllib.parse.urlparse(origin)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise RollcallError("Worker URL must be an http or https origin.")
    base = f"{parsed.scheme}://{parsed.netloc}"
    query = ""
    if days is not None:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        query = "?" + urllib.parse.urlencode({"days": days})
    url = f"{base}/export/routing-misses{query}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {worker_admin_key()}",
            "Accept": "application/json",
            "User-Agent": "rollcall-eval-import",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RollcallError(f"Worker export failed with HTTP {exc.code}.") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
        raise RollcallError("Unable to fetch routing misses from the Worker.") from None
    return confirmed_from_export(payload)


def import_misses(
    confirmed: list[dict[str, Any]],
    *,
    eval_path: str | Path | None = None,
    candidates_path: str | Path | None = None,
) -> dict[str, Any]:
    routing = load_eval(eval_path)
    candidates_file = Path(candidates_path) if candidates_path else DEFAULT_CANDIDATES
    existing = load_candidates(candidates_file)
    known = _case_requests(routing["cases"]) | _case_requests(existing["cases"])
    added = []
    skipped_duplicate = 0
    skipped_invalid = 0
    for item in confirmed:
        request = redact_request(str(item.get("request") or ""))
        expected = redact_request(str(item.get("expected") or ""))
        if not request or not expected:
            skipped_invalid += 1
            continue
        key = normalize_request(request)
        if key in known:
            skipped_duplicate += 1
            continue
        known.add(key)
        added.append({"request": request, "expected": expected, "kind": "imported"})
    cases = list(existing["cases"]) + added
    payload = {"fixtures": routing["fixtures"], "cases": cases}
    candidates_file.parent.mkdir(parents=True, exist_ok=True)
    candidates_file.write_text(dump_eval_yaml(payload, CANDIDATE_HEADER), encoding="utf-8")
    return {
        "path": str(candidates_file),
        "added": len(added),
        "skipped_duplicate": skipped_duplicate,
        "skipped_invalid": skipped_invalid,
        "total": len(cases),
    }


def promote_candidates(
    *,
    eval_path: str | Path | None = None,
    candidates_path: str | Path | None = None,
) -> dict[str, Any]:
    routing_file = Path(eval_path) if eval_path else DEFAULT_EVAL
    routing = load_eval(routing_file)
    candidates_file = Path(candidates_path) if candidates_path else DEFAULT_CANDIDATES
    if not candidates_file.is_file():
        raise RollcallError("Candidate file not found. Run rollcall eval --import-misses first.")
    candidates = load_candidates(candidates_file)
    fixture_names = {str(item.get("name")) for item in routing["fixtures"] if isinstance(item, dict)}
    known = _case_requests(routing["cases"])
    promoted = []
    remaining = []
    skipped_unmapped = 0
    skipped_duplicate = 0
    for case in candidates["cases"]:
        if not isinstance(case, dict) or not case.get("request"):
            remaining.append(case)
            continue
        request = redact_request(str(case["request"]))
        expected = case.get("expected")
        if expected is not None:
            expected = redact_request(str(expected))
        if not request:
            continue
        key = normalize_request(request)
        if key in known:
            skipped_duplicate += 1
            continue
        if expected is not None and expected not in fixture_names:
            skipped_unmapped += 1
            remaining.append(case)
            continue
        known.add(key)
        promoted.append({
            "request": request,
            "expected": expected,
            "kind": case.get("kind") or "imported",
        })
    if promoted:
        existing_text = routing_file.read_text(encoding="utf-8")
        appended = _yaml().safe_dump(
            promoted, sort_keys=False, allow_unicode=True, default_flow_style=False,
        )
        indented = "".join(
            ("  " + line if line.strip() else line) for line in appended.splitlines(True)
        )
        suffix = "" if existing_text.endswith("\n") else "\n"
        routing_file.write_text(existing_text + suffix + indented, encoding="utf-8")
    leftover = {"fixtures": routing["fixtures"], "cases": remaining}
    candidates_file.write_text(dump_eval_yaml(leftover, CANDIDATE_HEADER), encoding="utf-8")
    return {
        "promoted": len(promoted),
        "remaining": len(remaining),
        "skipped_unmapped": skipped_unmapped,
        "skipped_duplicate": skipped_duplicate,
        "eval_path": str(routing_file),
        "candidates_path": str(candidates_file),
    }

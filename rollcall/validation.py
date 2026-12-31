"""Input validation and secret screening. Errors never include submitted values."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

DataClass = Literal[
    "public", "personal", "family", "financial", "health",
    "business_confidential", "credentials_access",
]
Status = Literal["pending", "active", "rejected", "retired"]

TEXT_LIMITS = {
    "agent_id": 128,
    "name": 120,
    "purpose": 500,
    "description": 500,
    "owner": 120,
    "section": 60,
    "connectors": 100,
    "accounts": 120,
    "connector": 100,
    "tool": 100,
    "schedule": 120,
    "request": 1000,
    "review_by": 10,
    "status": 16,
    "format": 4,
    "example_requests": 300,
    "keywords": 60,
    "does_not_handle": 300,
    "handles": 300,
    "error_kind": 120,
    "outcome": 16,
    "bot_token": 128,
    "claim_secret": 128,
    "note": 500,
    "caller_agent_id": 128,
    "change_id": 128,
    "admin_agent_id": 128,
}
MAX_ITEMS = 50
MAX_DATA_CLASSES = 7
MAX_COUNT = 1_000_000
MAX_DAYS = 3650
MAX_INPUT_CHARS = 32_000

LIST_FIELDS = (
    "connectors", "accounts", "routines", "data_classes",
    "example_requests", "keywords", "does_not_handle",
)
ROUTING_FIELDS = ("example_requests", "keywords", "does_not_handle")
ROUTING_LIMITS = {"example_requests": 10, "keywords": 30, "does_not_handle": 10, "handles": 10}
PROFILE_FIELDS = (
    "name", "purpose", "owner", "section", "connectors", "accounts",
    "routines", "data_classes", "can_send_external", "can_spend", "review_by",
    "example_requests", "keywords", "does_not_handle",
)
REQUIRED_FIELDS = ("name", "purpose", "owner", "section")
STATUSES = ("pending", "active", "rejected", "retired")
DATA_CLASSES = (
    "public", "personal", "family", "financial", "health",
    "business_confidential", "credentials_access",
)


class RollcallError(ValueError):
    """A safe error whose message never contains submitted input."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Routine(Strict):
    name: str
    schedule: str


class Profile(Strict):
    name: str
    purpose: str
    owner: str
    section: str
    connectors: list[str]
    accounts: list[str]
    routines: list[Routine]
    data_classes: list[DataClass]
    can_send_external: bool
    can_spend: bool
    review_by: str
    example_requests: list[str] = []
    keywords: list[str] = []
    does_not_handle: list[str] = []


UUID_RE = re.compile(
    r"(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

PREFIXES = [
    # Not preceded by a word character, so "risk-based" and "task-list" are fine.
    re.compile(r"(?<![A-Za-z0-9])(?:sk|rk|pk|whsec)[-_](?:live[-_]|test[-_]|proj[-_]|ant[-_])?[A-Za-z0-9_-]+", re.I),
    re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9_]*", re.I),
    re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]*", re.I),
    re.compile(r"(?<![A-Za-z0-9])xox[a-z]*-[A-Za-z0-9-]*", re.I),
    re.compile(r"(?<![A-Za-z0-9])xox[abposr][A-Za-z0-9_-]*", re.I),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{8,}"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:hf_|glpat-|npm_|xai-|gsk_)[A-Za-z0-9_-]{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----", re.I),
    re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I),
    re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"),
    re.compile(
        r"(?:password|passwd|passphrase|pwd|secret|token|api[ _-]?key|private[ _-]?key|"
        r"client[ _-]?secret|access[ _-]?key|credential|authorization)"
        r"[A-Za-z0-9_]*[\"']?\s*[:=]\s*\S*",
        re.I,
    ),
    re.compile(r"(?<![A-Za-z0-9])(?:password|passwd|passphrase)\s+is\s+\S+", re.I),
]

SECRET_WORDS = {
    "password", "passwords", "passwd", "passphrase", "pwd", "secret", "secrets",
    "token", "tokens", "apikey", "apikeys", "credential", "credentials",
    "authorization", "auth", "bearer", "cookie", "cookies", "privatekey",
    "otp", "pin", "ssn", "sessionid",
}
SECRET_COMPACT = (
    "password", "passwd", "passphrase", "apikey", "privatekey", "secretkey",
    "accesskey", "clientsecret", "accesstoken", "refreshtoken", "authtoken",
    "connectionstring", "sessionid",
)
KNOWN_FIELDS = set(TEXT_LIMITS) | set(PROFILE_FIELDS) | {
    "agent_id", "count", "days", "since", "threshold", "status", "format",
    "outcome", "error_kind", "change_id", "caller_agent_id", "admin_agent_id",
    "bot_token", "claim_secret", "note", "claim_id",
}
# Identifier fields are validated as ids, never with the free-text secret heuristic.
ID_FIELDS = frozenset({
    "agent_id", "caller_agent_id", "change_id", "claim_id", "admin_agent_id",
})
AGENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")


def is_secret_field(name: str) -> bool:
    if name in KNOWN_FIELDS:
        return False
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    words = [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]
    compact = "".join(words)
    if any(w in SECRET_WORDS for w in words):
        return True
    if any(w in compact for w in SECRET_COMPACT):
        return True
    if "secret" in compact or "token" in compact or "credential" in compact:
        return True
    return bool(words and words[-1] in {"key", "keys"})


def entropy(value: str) -> float:
    if not value:
        return 0.0
    n = len(value)
    return -sum((c / n) * math.log2(c / n) for c in Counter(value).values())


def _random_chunk(chunk: str) -> bool:
    n = len(chunk)
    if n < 20:
        return False
    has_digit = any(c.isdigit() for c in chunk)
    has_alpha = any(c.isalpha() for c in chunk)
    upper = sum(c.isupper() for c in chunk)
    lower = sum(c.islower() for c in chunk)
    h = entropy(chunk)
    if re.fullmatch(r"[0-9a-fA-F]+", chunk) and n >= 32 and h >= 3.0:
        return True
    if has_digit and has_alpha:
        return h >= 3.0
    if n >= 24 and upper >= 3 and lower >= 3:
        # Random mixed-case strings switch case frequently; CamelCase names less so.
        transitions = sum(1 for a, b in zip(chunk, chunk[1:]) if a.islower() != b.islower())
        return transitions >= 6 and h >= 3.5
    if n >= 20 and chunk.isdigit():
        # Long numeric strings can be recovery codes or payment data.
        return True
    return False


def is_id_field(name: str) -> bool:
    return name in ID_FIELDS or (name in KNOWN_FIELDS and name.endswith("_id"))


def validate_id_value(value: str, field: str) -> None:
    """Accept UUIDs and the existing agent_id format; bound length. No secret heuristic."""
    text_value = value.strip()
    if field in {"change_id", "claim_id"}:
        if not re.fullmatch(r"[1-9][0-9]{0,9}", text_value) or int(text_value) > 1_000_000_000:
            raise RollcallError(f"{field}: must be a positive integer id.")
        return
    limit = TEXT_LIMITS.get(field, 128)
    if not text_value:
        raise RollcallError(f"{field}: must not be empty.")
    if len(text_value) > limit:
        raise RollcallError(f"{field}: maximum length is {limit} characters.")
    if UUID_RE.fullmatch(text_value) or AGENT_ID_RE.fullmatch(text_value):
        return
    raise RollcallError(
        f"{field}: use letters, digits, dots, underscores, colons, or hyphens, starting with a letter or digit."
    )


def looks_like_secret(value: str, *, allow_uuid: bool = False) -> bool:
    text = unicodedata.normalize("NFKC", value)
    if allow_uuid and UUID_RE.fullmatch(text):
        return False
    if any(p.search(text) for p in PREFIXES):
        return True

    for candidate in re.findall(r"[A-Za-z0-9_+/=.-]+", text):
        candidate = candidate.strip(".")
        if not candidate:
            continue
        chunks = re.split(r"[^A-Za-z0-9]+", candidate)
        if any(_random_chunk(c) for c in chunks):
            return True
        if UUID_RE.search(candidate):
            return True
        # Tokens can contain separators (base64url). Readable slugs consist of words.
        parts = [c for c in chunks if c]
        if len(parts) > 1 and len(candidate) >= 24:
            compact = "".join(parts)
            mixed = [p for p in parts if any(c.isdigit() for c in p) and any(c.isalpha() for c in p)]
            mixed_chars = sum(len(p) for p in mixed)
            if (
                any(c.isdigit() for c in compact)
                and any(c.isalpha() for c in compact)
                and entropy(compact) >= 3.5
                and mixed_chars >= max(12, len(compact) * 0.4)
            ):
                return True
        if "/" in candidate or "+" in candidate or "=" in candidate:
            for token in [candidate]:
                if len(token) >= 32:
                    compact = re.sub(r"[^A-Za-z0-9]", "", token)
                    if (
                        any(c.isdigit() for c in compact)
                        and any(c.isalpha() for c in compact)
                        and entropy(compact) >= 3.8
                    ):
                        return True
    return False


def screen(value: Any, field: str = "input") -> None:
    """Recursively screen keys and values before any other validation."""
    budget = {"nodes": 0, "chars": 0}

    def walk(v: Any, label: str, depth: int) -> None:
        budget["nodes"] += 1
        if depth > 8 or budget["nodes"] > 2000:
            raise RollcallError("Input is too large or too deeply nested.")
        if isinstance(v, str):
            budget["chars"] += len(v)
            if budget["chars"] > MAX_INPUT_CHARS:
                raise RollcallError("Input exceeds the maximum total length.")
            if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in v):
                # Secrets are checked first after stripping invisible characters.
                cleaned = "".join(
                    c for c in v if unicodedata.category(c) not in {"Cf", "Cs"}
                )
                if is_id_field(label):
                    validate_id_value(cleaned, label)
                elif label not in {"bot_token", "claim_secret"} and (
                    looks_like_secret(cleaned, allow_uuid=label == "agent_id") or looks_like_secret(
                        "".join(c if unicodedata.category(c) != "Cc" else " " for c in cleaned),
                        allow_uuid=label == "agent_id",
                    )
                ):
                    raise RollcallError(f"{label}: possible secret rejected. Store labels only.")
                raise RollcallError(f"{label}: control characters and line breaks are not allowed.")
            if is_id_field(label):
                validate_id_value(v, label)
            elif label not in {"bot_token", "claim_secret"} and looks_like_secret(v, allow_uuid=label == "agent_id"):
                raise RollcallError(f"{label}: possible secret rejected. Store labels only.")
        elif isinstance(v, dict):
            for k, item in v.items():
                if not isinstance(k, str):
                    raise RollcallError("Field names must be strings.")
                budget["chars"] += len(k)
                if len(k) > 128 or budget["chars"] > MAX_INPUT_CHARS:
                    raise RollcallError("Input exceeds the maximum total length.")
                if is_secret_field(k):
                    raise RollcallError("Fields that refer to secrets or credentials are not accepted.")
                if k not in KNOWN_FIELDS:
                    if looks_like_secret(k):
                        raise RollcallError("Possible secret rejected. Store labels only.")
                    # Also screen the value so a secret in an unknown field gets the same response.
                    walk(item, "unknown field", depth + 1)
                    raise RollcallError("Unknown field rejected.")
                walk(item, k, depth + 1)
        elif isinstance(v, (list, tuple)):
            if len(v) > 100:
                raise RollcallError(f"{label}: too many items.")
            for item in v:
                walk(item, label, depth + 1)
        elif isinstance(v, float) and not math.isfinite(v):
            raise RollcallError(f"{label}: number must be finite.")
        elif isinstance(v, int) and not isinstance(v, bool):
            if abs(v) > 1_000_000_000:
                raise RollcallError(f"{label}: number is outside the allowed range.")
        elif v is not None and not isinstance(v, (bool, int, float)):
            raise RollcallError(f"{label}: unsupported value type.")

    walk(value, field, 0)


def check_keys(data: Any, allowed: set[str] | tuple[str, ...]) -> None:
    if not isinstance(data, dict):
        raise RollcallError("Expected an object.")
    screen(data)
    if any(k not in allowed for k in data):
        raise RollcallError("Unknown field rejected.")


def text(value: Any, field: str) -> str:
    limit = TEXT_LIMITS[field]
    if not isinstance(value, str):
        raise RollcallError(f"{field}: must be a string.")
    screen(value, field)
    value = value.strip()
    if not value:
        raise RollcallError(f"{field}: must not be empty.")
    if len(value) > limit:
        raise RollcallError(f"{field}: maximum length is {limit} characters.")
    return value


def agent_id(value: Any) -> str:
    result = text(value, "agent_id")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", result):
        raise RollcallError(
            "agent_id: use letters, digits, dots, underscores, colons, or hyphens, starting with a letter or digit."
        )
    return result


def integer(value: Any, field: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise RollcallError(f"{field}: must be an integer from {minimum} to {maximum}.")
    return value


def choice(value: Any, field: str, options: tuple[str, ...]) -> str:
    result = text(value, field)
    if result not in options:
        raise RollcallError(f"{field}: must be one of {', '.join(options)}.")
    return result


ABBREVIATIONS = re.compile(r"\b(?:e\.g|i\.e|etc|mr|mrs|ms|dr|vs|inc|u\.s)\.", re.I)


def sentence_count(value: str) -> int:
    cleaned = ABBREVIATIONS.sub(lambda m: m.group(0).replace(".", ""), value)
    parts = re.split(r"[.!?]+(?:[\"')\]]+)?(?:\s+|$)", cleaned)
    return sum(1 for p in parts if p.strip())


def _unique(items: list[Any]) -> list[Any]:
    result: list[Any] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


def profile_fields(data: dict[str, Any]) -> dict[str, Any]:
    check_keys(data, PROFILE_FIELDS)
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key in ("name", "owner", "section"):
            out[key] = text(value, key)
        elif key == "purpose":
            purpose = text(value, key)
            if sentence_count(purpose) > 2:
                raise RollcallError("purpose: must be one or two sentences.")
            out[key] = purpose
        elif key in LIST_FIELDS:
            if not isinstance(value, list):
                raise RollcallError(f"{key}: must be a list.")
            if key in ROUTING_LIMITS:
                limit = ROUTING_LIMITS[key]
            else:
                limit = MAX_DATA_CLASSES if key == "data_classes" else MAX_ITEMS
            if len(value) > limit:
                raise RollcallError(f"{key}: maximum is {limit} items.")
            items: list[Any] = []
            for item in value:
                if key == "routines":
                    check_keys(item, ("name", "schedule"))
                    if "name" not in item or "schedule" not in item:
                        raise RollcallError("routines: each item needs name and schedule.")
                    items.append({
                        "name": text(item["name"], "name"),
                        "schedule": text(item["schedule"], "schedule"),
                    })
                elif key == "data_classes":
                    if not isinstance(item, str) or item not in DATA_CLASSES:
                        raise RollcallError(f"data_classes: allowed values are {', '.join(DATA_CLASSES)}.")
                    items.append(item)
                else:
                    items.append(text(item, key))
            out[key] = _unique(items)
        elif key in ("can_send_external", "can_spend"):
            if type(value) is not bool:
                raise RollcallError(f"{key}: must be true or false.")
            out[key] = value
        elif key == "review_by":
            day = text(value, key)
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                    raise ValueError
                date.fromisoformat(day)
            except ValueError:
                raise RollcallError("review_by: must be a valid date in YYYY-MM-DD format.") from None
            out[key] = day
    return out


def validate_full_profile(data: dict[str, Any]) -> dict[str, Any]:
    try:
        return Profile.model_validate(data).model_dump()
    except ValidationError as exc:
        fields = sorted({
            str(e["loc"][0]) if e["loc"] and e["loc"][0] in KNOWN_FIELDS else "profile"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        })
        raise RollcallError(f"Invalid or missing fields: {', '.join(fields)}.") from None

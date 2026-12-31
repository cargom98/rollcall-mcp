"""Per-bot identity tokens. Only hashes are persisted."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Any

from .validation import RollcallError

TOKEN_PREFIX = "rc_bot_"
CLAIM_PREFIX = "rc_claim_"
TOKEN_BYTES = 32
MAX_OPEN_CLAIMS = 3
SAVE_NOTICE = (
    "Save bot_token in this bot's own private storage. "
    "Never put it in shared folders, chat, or logs. It is shown only once."
)
CLAIM_SAVE_NOTICE = (
    "Save claim_secret in this bot's own private storage. "
    "Never put it in shared folders, chat, or logs. It is shown only once. "
    "Tell the owner the verification_code so they can match this claim before approving."
)
IDENTITY_TOOLS = frozenset({
    "register_agent", "update_agent", "heartbeat", "report_usage",
    "get_my_record", "route_feedback",
})


def require_bot_tokens() -> bool:
    raw = os.environ.get("REQUIRE_BOT_TOKENS", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def token_ttl_days() -> int:
    """Optional token lifetime. 0 (the default) means tokens do not expire."""
    raw = os.environ.get("BOT_TOKEN_TTL_DAYS", "0").strip()
    if not raw:
        return 0
    try:
        days = int(raw)
    except ValueError:
        return 0
    return days if days > 0 else 0


def pepper() -> str:
    return os.environ.get("BOT_TOKEN_PEPPER", "") or ""


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def generate_claim_secret() -> str:
    return CLAIM_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def verification_code(secret: str) -> str:
    material = f"rollcall-claim-verify:{secret}"
    return hashlib.sha256(material.encode("utf-8", errors="surrogatepass")).hexdigest()[:8].upper()


def hash_token(token: str) -> str:
    secret = pepper()
    material = token if not secret else f"{secret}:{token}"
    return hashlib.sha256(material.encode("utf-8", errors="surrogatepass")).hexdigest()


def tokens_match(token: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), stored_hash)


def parse_token(value: Any) -> str:
    if not isinstance(value, str):
        raise RollcallError("bot_token: missing or invalid.")
    token = value.strip()
    if not token.startswith(TOKEN_PREFIX) or len(token) < len(TOKEN_PREFIX) + 32 or len(token) > 128:
        raise RollcallError("bot_token: missing or invalid.")
    if any(c.isspace() for c in token):
        raise RollcallError("bot_token: missing or invalid.")
    return token


def parse_claim_secret(value: Any) -> str:
    if not isinstance(value, str):
        raise RollcallError("claim_secret: missing or invalid.")
    secret = value.strip()
    if not secret.startswith(CLAIM_PREFIX) or len(secret) < len(CLAIM_PREFIX) + 32 or len(secret) > 128:
        raise RollcallError("claim_secret: missing or invalid.")
    if any(c.isspace() for c in secret):
        raise RollcallError("claim_secret: missing or invalid.")
    return secret

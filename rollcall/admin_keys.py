"""Admin key storage and verification. Only SHA-256 hashes are persisted."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from . import validation as v
from .validation import RollcallError

KEY_PREFIX = "rc_admin_"
SCOPES = ("read", "manage")
READ_TOOLS = frozenset({
    "list_agents", "get_agent", "find_overlaps", "access_vs_use",
    "stale_agents", "blast_radius", "export_inventory",
    "routing_misses", "connector_health",
})
MANAGE_TOOLS = frozenset({"approve_agent", "reject_agent", "retire_agent"})


def allowed_tools(scope: str) -> frozenset[str]:
    if scope == "read":
        return READ_TOOLS
    if scope == "manage":
        return READ_TOOLS | MANAGE_TOOLS
    return frozenset()


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()


def initial_digest(key: str | None) -> str:
    if key is None or key == "":
        raise RollcallError("Admin server requires ROLLCALL_ADMIN_KEY; the server will not start without it.")
    if not isinstance(key, str):
        raise RollcallError("ROLLCALL_ADMIN_KEY is invalid.")
    return hash_key(key)


def label(value: Any) -> str:
    if not isinstance(value, str):
        raise RollcallError("label: must be a string.")
    normalized = value.strip()
    if not normalized or len(normalized) > 120:
        raise RollcallError("label: must contain 1 to 120 characters.")
    if KEY_PREFIX in value.lower():
        raise RollcallError("label: possible secret rejected. Use a descriptive name.")
    try:
        v.screen(value, "label")
    except RollcallError:
        raise RollcallError("label: invalid or secret-like value; use a single-line descriptive name.") from None
    return normalized


def verify(conn, digest: str) -> tuple[dict[str, Any] | None, str | None]:
    """Compare against active keys without stopping at the first match."""
    match = None
    for row in conn.execute(
        "SELECT label, scope, key_hash FROM admin_keys WHERE revoked_at IS NULL"
    ):
        if hmac.compare_digest(digest, row["key_hash"]):
            match = {"label": row["label"], "scope": row["scope"]}
    if match is not None:
        return match, None
    for row in conn.execute(
        "SELECT label, scope, key_hash FROM admin_keys WHERE revoked_at IS NOT NULL"
    ):
        if hmac.compare_digest(digest, row["key_hash"]):
            return {"label": row["label"], "scope": row["scope"]}, "ROLLCALL_ADMIN_KEY has been revoked."
    return None, "ROLLCALL_ADMIN_KEY is invalid or unknown."


class AdminKeys:
    def create_admin_key(self, name: str, scope: str) -> str:
        name = label(name)
        if scope not in SCOPES:
            raise RollcallError("scope: must be read or manage.")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self.transaction(write=True) as conn:
            if conn.execute("SELECT 1 FROM admin_keys WHERE label = ?", (name,)).fetchone():
                raise RollcallError("An admin key with this label already exists. Choose a different label.")
            stamp = self.stamp()
            conn.execute(
                "INSERT INTO admin_keys(label, scope, key_hash, created_at) VALUES (?, ?, ?, ?)",
                (name, scope, hash_key(key), stamp),
            )
            self._audit(conn, stamp, "admin", "", "admin_key_create", {"key_label": name, "scope": scope})
        return key

    def list_admin_keys(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            return [
                dict(r) for r in conn.execute(
                    "SELECT label, scope, created_at, last_used_at, revoked_at FROM admin_keys ORDER BY label"
                )
            ]

    def revoke_admin_key(self, name: str) -> None:
        name = label(name)
        with self.transaction(write=True) as conn:
            row = conn.execute(
                "SELECT scope, revoked_at FROM admin_keys WHERE label = ?", (name,)
            ).fetchone()
            if row is None:
                raise RollcallError("Admin key label not found.")
            if row["revoked_at"] is not None:
                raise RollcallError("Admin key is already revoked.")
            stamp = self.stamp()
            conn.execute("UPDATE admin_keys SET revoked_at = ? WHERE label = ?", (stamp, name))
            self._audit(
                conn, stamp, "admin", "", "admin_key_revoke",
                {"key_label": name, "scope": row["scope"]},
            )

    def authenticate_admin(self, digest: str) -> dict[str, Any]:
        with self.transaction() as conn:
            match, error = verify(conn, digest)
        if error:
            raise RollcallError(error)
        return match

    def authorize_admin_call(
        self, digest: str, tool: str, *, startup_scope: str, target: str = ""
    ) -> dict[str, Any]:
        error = None
        with self.transaction(write=True) as conn:
            match, error = verify(conn, digest)
            stamp = self.stamp()
            recorded = tool if tool in READ_TOOLS or tool in MANAGE_TOOLS else "<unknown>"
            if error is None:
                allowed = allowed_tools(match["scope"]) & allowed_tools(startup_scope)
                if tool in (READ_TOOLS | MANAGE_TOOLS) and tool not in allowed:
                    error = "This admin key does not permit this tool."
                conn.execute(
                    "UPDATE admin_keys SET last_used_at = ? WHERE label = ?",
                    (stamp, match["label"]),
                )
            self._audit(
                conn, stamp, "admin", target, "admin_tool_call",
                {
                    "key_label": match["label"] if match else None,
                    "tool": recorded,
                    "decision": "denied" if error else "allowed",
                },
            )
        # Raise after committing so denied attempts remain in the audit log.
        if error:
            raise RollcallError(error)
        return match

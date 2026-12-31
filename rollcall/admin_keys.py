"""Admin key storage and verification. Only SHA-256 hashes are persisted."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from . import admin_binding
from . import validation as v
from .validation import RollcallError

KEY_PREFIX = "rc_admin_"
SCOPES = ("read", "manage")
AGENT_TOOLS = frozenset({
    "register_agent", "update_agent", "heartbeat", "report_usage",
    "who_handles", "get_my_record", "route_feedback",
    "claim_agent", "collect_token",
})
READ_TOOLS = frozenset({
    "list_agents", "get_agent", "find_overlaps", "access_vs_use",
    "stale_agents", "blast_radius", "export_inventory",
    "routing_misses", "connector_health", "list_pending_changes",
    "list_claims", "check_new_agent", "digest", "token_hygiene",
})
MANAGE_TOOLS = frozenset({
    "approve_agent", "reject_agent", "retire_agent",
    "approve_pending_change", "reject_pending_change",
    "approve_claim", "reject_claim",
    "reissue_bot_token", "revoke_bot_token",
})
ADMIN_TOOLS = READ_TOOLS | MANAGE_TOOLS


def allowed_tools(scope: str) -> frozenset[str]:
    if scope == "read":
        return READ_TOOLS
    if scope == "manage":
        return AGENT_TOOLS | READ_TOOLS | MANAGE_TOOLS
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
        "SELECT label, scope, key_hash, agent_id FROM admin_keys WHERE revoked_at IS NULL"
    ):
        if hmac.compare_digest(digest, row["key_hash"]):
            match = {"label": row["label"], "scope": row["scope"], "agent_id": row["agent_id"]}
    if match is not None:
        return match, None
    for row in conn.execute(
        "SELECT label, scope, key_hash, agent_id FROM admin_keys WHERE revoked_at IS NOT NULL"
    ):
        if hmac.compare_digest(digest, row["key_hash"]):
            return {
                "label": row["label"], "scope": row["scope"], "agent_id": row["agent_id"],
            }, "ROLLCALL_ADMIN_KEY has been revoked."
    return None, "ROLLCALL_ADMIN_KEY is invalid or unknown."


class AdminKeys:
    def create_admin_key(self, name: str, scope: str, agent_id: str | None = None) -> str:
        name = label(name)
        if scope not in SCOPES:
            raise RollcallError("scope: must be read or manage.")
        bound = None
        allowed = admin_binding.admin_agent_ids()
        if agent_id is not None:
            bound = v.agent_id(agent_id)
            if allowed and bound not in allowed:
                raise RollcallError("agent_id: must be one of the ADMIN_AGENT_IDS values.")
        elif allowed:
            raise RollcallError("Admin keys require --agent-id when ADMIN_AGENT_IDS is set.")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self.transaction(write=True) as conn:
            if conn.execute("SELECT 1 FROM admin_keys WHERE label = ?", (name,)).fetchone():
                raise RollcallError("An admin key with this label already exists. Choose a different label.")
            stamp = self.stamp()
            conn.execute(
                "INSERT INTO admin_keys(label, scope, key_hash, created_at, agent_id) VALUES (?, ?, ?, ?, ?)",
                (name, scope, hash_key(key), stamp, bound),
            )
            self._audit(
                conn, stamp, "admin", "", "admin_key_create",
                {"key_label": name, "scope": scope, "agent_id": bound},
            )
        return key

    def list_admin_keys(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            return [
                dict(r) for r in conn.execute(
                    "SELECT label, scope, agent_id, created_at, last_used_at, revoked_at FROM admin_keys ORDER BY label"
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
        self,
        digest: str,
        tool: str,
        *,
        startup_scope: str,
        target: str = "",
        caller_agent_id: str | None = None,
    ) -> dict[str, Any]:
        error = None
        decision = "allowed"
        with self.transaction(write=True) as conn:
            match, error = verify(conn, digest)
            stamp = self.stamp()
            known = AGENT_TOOLS | ADMIN_TOOLS
            recorded = tool if tool in known else "<unknown>"
            if error is None:
                allowed = allowed_tools(match["scope"]) & allowed_tools(startup_scope)
                if tool in known and tool not in allowed:
                    error = "This admin key does not permit this tool."
                    decision = "denied"
                elif tool in ADMIN_TOOLS:
                    bind_error = admin_binding.check_admin_caller(
                        tool=tool,
                        caller_agent_id=caller_agent_id,
                        bound_agent_id=match.get("agent_id"),
                    )
                    if bind_error:
                        error = bind_error
                        decision = "denied_admin_agent"
                conn.execute(
                    "UPDATE admin_keys SET last_used_at = ? WHERE label = ?",
                    (stamp, match["label"]),
                )
            elif error:
                decision = "denied"
            self._audit(
                conn, stamp, "admin", target, "admin_tool_call",
                {
                    "key_label": match["label"] if match else None,
                    "tool": recorded,
                    "decision": decision if error else "allowed",
                    "caller_agent_id": caller_agent_id,
                    "credential_subject": match["label"] if match else None,
                },
            )
        # Raise after committing so denied attempts remain in the audit log.
        if error:
            raise RollcallError(error)
        return match

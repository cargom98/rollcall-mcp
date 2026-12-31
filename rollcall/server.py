"""Role-specific FastMCP servers."""
from __future__ import annotations

import logging
import os
import sqlite3
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from . import admin_binding
from . import admin_keys
from . import bot_tokens
from . import validation as v
from .storage import Store
from .validation import DataClass, RollcallError, Routine, Status


class SafeFormatter(logging.Formatter):
    """Drop SDK log details, which may contain rejected input."""

    def format(self, record: logging.LogRecord) -> str:
        return f"rollcall: {record.levelname}: SDK event suppressed to protect request data"


def protect_logging() -> None:
    handler = logging.StreamHandler()  # stderr
    handler.setFormatter(SafeFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    for name, logger in logging.Logger.manager.loggerDict.items():
        if isinstance(logger, logging.Logger):
            logger.handlers = []
            logger.propagate = True
            if name.startswith(("mcp", "FastMCP")):
                logger.setLevel(logging.WARNING)


class RegistryServer(FastMCP):
    _admin_db: Store | None = None
    _store: Store

    def _authorize(self, name: str, arguments: dict[str, Any]) -> None:
        if self._admin_db is None:
            return
        target = ""
        if (
            name in {"get_agent", "approve_agent", "reject_agent", "retire_agent"}
            and isinstance(arguments, dict)
            and "agent_id" in arguments
        ):
            try:
                candidate = v.agent_id(arguments["agent_id"])
                self._admin_db.get(candidate)
                target = candidate
            except RollcallError:
                pass
        caller = None
        if isinstance(arguments, dict) and "caller_agent_id" in arguments:
            caller = arguments.get("caller_agent_id")
            if caller is not None and not isinstance(caller, str):
                caller = str(caller)
        self._admin_db.authorize_admin_call(
            self._admin_digest, name, startup_scope=self._admin_scope, target=target,
            caller_agent_id=caller,
        )

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        error = None
        try:
            self._authorize(name, arguments)
            tool = self._tool_manager.get_tool(name)
            if tool is None:
                raise RollcallError("Unknown tool for this role.")
            allowed = set(tool.parameters.get("properties", {}))
            v.check_keys(arguments, allowed)
            required = tool.parameters.get("required", [])
            missing = [key for key in required if key not in arguments]
            if missing:
                raise RollcallError(f"Missing required fields: {', '.join(missing)}.")
            for key, value in arguments.items():
                if value is None:
                    raise RollcallError(f"{key}: null is not allowed; omit the field instead.")
            call_args = dict(arguments)
            call_args.pop("caller_agent_id", None)
            if name in bot_tokens.IDENTITY_TOOLS:
                aid = call_args.get("agent_id")
                token = call_args.get("bot_token")
                creating = name == "register_agent" and isinstance(aid, str) and not self._store.agent_exists(aid)
                if not creating:
                    self._store.authorize_bot_token(
                        aid, token, name,
                        actor="agent" if self._admin_db is None else "admin",
                    )
            # Invoke the application function directly so no implicit coercion or
            # framework validation error can expose submitted values.
            return tool.fn(**call_args)
        except RollcallError as exc:
            error = str(exc)
        except sqlite3.Error:
            error = "Database operation failed; retry later."
        except Exception:
            error = "Internal error while processing the request."
        raise ToolError(error)


def _supplied(fields: dict[str, Any]) -> dict[str, Any]:
    return {k: value for k, value in fields.items() if value is not None}


def create_server(role: str, store: Store | None = None) -> RegistryServer:
    if role not in ("agent", "admin"):
        raise RollcallError("Role must be agent or admin.")
    db = store if store is not None else Store()
    admin_digest = None
    identity = None
    if role == "admin":
        admin_digest = admin_keys.initial_digest(os.environ.get("ROLLCALL_ADMIN_KEY"))
        identity = db.authenticate_admin(admin_digest)
    instructions = (
        "Register each bot with its own platform ID and keep its inventory record current. "
        "Store account labels only, never credentials. New registrations require owner approval. "
        "Save the bot_token from the first registration in this bot's private storage and send it "
        "on later register_agent, update_agent, heartbeat, report_usage, get_my_record, and route_feedback calls."
        if role == "agent"
        else "Owner-only inventory administration for rollcall."
    )
    server = RegistryServer(f"rollcall-{role}", instructions=instructions, log_level="WARNING")
    server._store = db
    if identity is not None:
        server._admin_db = db
        server._admin_digest = admin_digest
        server._admin_scope = identity["scope"]
        admin_binding.warn_if_unbound()

    allowed = (
        admin_keys.AGENT_TOOLS
        if role == "agent"
        else admin_keys.allowed_tools(identity["scope"])
    )
    actor = "agent" if role == "agent" else "admin"
    lock_active = role == "agent"

    def tool(fn):
        if fn.__name__ not in allowed:
            return fn
        server.add_tool(fn)
        registered = server._tool_manager.get_tool(fn.__name__)
        registered.parameters["additionalProperties"] = False
        for key, schema in registered.parameters.get("properties", {}).items():
            if "anyOf" in schema:
                non_null = [o for o in schema["anyOf"] if o.get("type") != "null"]
                if len(non_null) == 1:
                    del schema["anyOf"]
                    schema.update(non_null[0])
                if "default" in schema and schema["default"] is None:
                    del schema["default"]
            _limit_schema(schema, v.TEXT_LIMITS.get(key, 0), key)
        if role == "admin" and fn.__name__ in admin_keys.ADMIN_TOOLS:
            registered.parameters.setdefault("properties", {})["caller_agent_id"] = {
                "type": "string", "minLength": 1, "maxLength": 128,
            }
        return fn

    @tool
    def register_agent(
        agent_id: str,
        name: str,
        purpose: str,
        owner: str,
        section: str,
        connectors: list[str] | None = None,
        accounts: list[str] | None = None,
        routines: list[Routine] | None = None,
        data_classes: list[DataClass] | None = None,
        can_send_external: bool | None = None,
        can_spend: bool | None = None,
        review_by: str | None = None,
        example_requests: list[str] | None = None,
        keywords: list[str] | None = None,
        does_not_handle: list[str] | None = None,
        bot_token: str | None = None,
    ) -> dict[str, Any]:
        """Register a bot as pending owner approval. Re-registering updates supplied fields and keeps status. Use account labels only, never credentials."""
        fields = dict(
            name=name, purpose=purpose, owner=owner, section=section,
            connectors=connectors, accounts=accounts, routines=routines,
            data_classes=data_classes, can_send_external=can_send_external,
            can_spend=can_spend, review_by=review_by,
            example_requests=example_requests, keywords=keywords, does_not_handle=does_not_handle,
        )
        return db.register(agent_id, _supplied(fields), actor=actor, lock_active=lock_active)

    @tool
    def update_agent(
        agent_id: str,
        name: str | None = None,
        purpose: str | None = None,
        owner: str | None = None,
        section: str | None = None,
        connectors: list[str] | None = None,
        accounts: list[str] | None = None,
        routines: list[Routine] | None = None,
        data_classes: list[DataClass] | None = None,
        can_send_external: bool | None = None,
        can_spend: bool | None = None,
        review_by: str | None = None,
        example_requests: list[str] | None = None,
        keywords: list[str] | None = None,
        does_not_handle: list[str] | None = None,
        bot_token: str | None = None,
    ) -> dict[str, Any]:
        """Partially update a registered bot. Supplied lists replace existing lists. Status can only be changed by the owner."""
        fields = dict(
            name=name, purpose=purpose, owner=owner, section=section,
            connectors=connectors, accounts=accounts, routines=routines,
            data_classes=data_classes, can_send_external=can_send_external,
            can_spend=can_spend, review_by=review_by,
            example_requests=example_requests, keywords=keywords, does_not_handle=does_not_handle,
        )
        return db.update(agent_id, _supplied(fields), actor=actor, lock_active=lock_active)

    @tool
    def heartbeat(agent_id: str, bot_token: str | None = None) -> dict[str, Any]:
        """Record that a registered bot is still active."""
        return db.heartbeat(agent_id, actor=actor)

    @tool
    def report_usage(
        agent_id: str,
        connector: str,
        tool: str,
        count: int = 1,
        outcome: Literal["ok", "error"] | None = None,
        error_kind: str | None = None,
        bot_token: str | None = None,
    ) -> dict[str, Any]:
        """Add connector and tool usage counts. Optionally report outcome (ok or error) and a short error_kind label. Do not include tool arguments, results, or raw error text."""
        return db.report_usage(agent_id, connector, tool, count, outcome, error_kind, actor=actor)

    @tool
    def who_handles(request: str) -> dict[str, Any]:
        """Find up to three active bots matching a request, with verdict, confidence, matched terms, reasons, warnings, and next step. Check this before creating a new bot."""
        return db.who_handles(request)

    @tool
    def route_feedback(
        agent_id: str, request: str, outcome: Literal["mine", "not_mine", "partial"],
        bot_token: str | None = None,
    ) -> dict[str, Any]:
        """Report whether a routed request belonged to this bot: mine, not_mine, or partial. Used to improve later routing."""
        return db.route_feedback(agent_id, request, outcome, actor=actor)

    @tool
    def get_my_record(agent_id: str, bot_token: str | None = None) -> dict[str, Any]:
        """Read the inventory record for the given bot ID, with quality hints for improving routing."""
        return db.my_record(agent_id)

    @tool
    def claim_agent(agent_id: str, note: str) -> dict[str, Any]:
        """Request a bot token for an existing record that has none. Returns claim_id, a one-time claim_secret, and a verification_code."""
        return db.claim_agent(agent_id, note, actor=actor)

    @tool
    def collect_token(agent_id: str, claim_id: int, claim_secret: str) -> dict[str, Any]:
        """Collect a bot token once after the owner approved a claim. Requires the claim_secret from claim_agent."""
        return db.collect_token(agent_id, claim_id, claim_secret, actor=actor)

    @tool
    def list_agents(status: Status | None = None, section: str | None = None) -> dict[str, Any]:
        """List the full inventory, optionally filtered by status and section. Starts with summary counts for the whole inventory."""
        return {
            "summary": db.summary(),
            "agents": db.list_agents(status=status, section=section),
        }

    @tool
    def get_agent(agent_id: str) -> dict[str, Any]:
        """Read a bot record, its reported usage, and its 100 most recent audit entries."""
        return db.detail(agent_id)

    @tool
    def approve_agent(agent_id: str) -> dict[str, Any]:
        """Approve a bot and set its status to active."""
        return db.set_status(agent_id, "active", admin_digest=admin_digest)

    @tool
    def reject_agent(agent_id: str) -> dict[str, Any]:
        """Reject a bot so it is excluded from routing."""
        return db.set_status(agent_id, "rejected", admin_digest=admin_digest)

    @tool
    def retire_agent(agent_id: str) -> dict[str, Any]:
        """Retire a bot, revoke its token, and reject open or uncollected claims."""
        return db.set_status(agent_id, "retired", admin_digest=admin_digest)

    @tool
    def find_overlaps(threshold: float = 0.5) -> dict[str, Any]:
        """Find active or pending bots with overlapping purposes and access. Score = 0.7 * purpose cosine + 0.3 * access Jaccard."""
        return db.find_overlaps(threshold)

    @tool
    def check_new_agent(
        name: str,
        description: str,
        handles: list[str] | None = None,
        does_not_handle: list[str] | None = None,
        merge_threshold: float | None = None,
        extend_threshold: float | None = None,
        match_threshold: float | None = None,
    ) -> dict[str, Any]:
        """Read-only check before creating a bot. Returns ranked existing matches, overlap scores, and a create, extend, or merge recommendation."""
        return db.check_new_agent(
            name, description, handles, does_not_handle,
            merge_threshold, extend_threshold, match_threshold,
        )

    @tool
    def access_vs_use(days: int = 30) -> dict[str, Any]:
        """Flag declared connectors without recent reported usage and recent usage of undeclared connectors."""
        return db.access_vs_use(days)

    @tool
    def stale_agents(days: int = 14) -> dict[str, Any]:
        """Find non-retired bots with an old heartbeat or a past review date."""
        return db.stale_agents(days)

    @tool
    def blast_radius() -> dict[str, Any]:
        """Score active and pending bots from 0 to 100 using documented data, sending, spending, and connector weights."""
        return db.blast_radius()

    @tool
    def export_inventory(format: Literal["md", "json"] = "json") -> dict[str, Any]:
        """Export the full inventory as Markdown or JSON, with summary counts first."""
        return {"summary": db.summary(), "format": format, "content": db.export(format)}

    @tool
    def routing_misses(days: int = 30) -> dict[str, Any]:
        """List not_mine routing feedback grouped by bot, with a hint to fix each bot's purpose or examples."""
        return db.routing_misses(days)

    @tool
    def connector_health(days: int = 7) -> dict[str, Any]:
        """Show ok and error counts per connector from usage reported with an outcome, and which bots are affected."""
        return db.connector_health(days)

    @tool
    def digest(since: int = 7) -> dict[str, Any]:
        """Return a compact weekly health digest: newly stale bots, connector errors, routing misses, pending work, and active bots without a token."""
        return db.digest(since)

    @tool
    def list_pending_changes(status: str | None = None) -> dict[str, Any]:
        """List queued profile changes for approved bots. Defaults to changes still waiting for owner review."""
        return {"changes": db.list_pending_changes("pending" if status is None else status)}

    @tool
    def approve_pending_change(change_id: int) -> dict[str, Any]:
        """Apply a queued profile change to an approved bot."""
        return db.resolve_pending_change(change_id, "approved", admin_digest=admin_digest)

    @tool
    def reject_pending_change(change_id: int) -> dict[str, Any]:
        """Reject a queued profile change and leave the approved bot record unchanged."""
        return db.resolve_pending_change(change_id, "rejected", admin_digest=admin_digest)

    @tool
    def list_claims(status: str | None = None) -> dict[str, Any]:
        """List bot-token claims. Defaults to claims still waiting for owner review."""
        return {"claims": db.list_claims("pending" if status is None else status)}

    @tool
    def token_hygiene(days: int = 30) -> dict[str, Any]:
        """List bot tokens by last use, flag tokens unused for N days, and list active agents that still have no token. Use the missing-token list as a readiness check before REQUIRE_BOT_TOKENS=true."""
        return db.token_hygiene(days)

    @tool
    def approve_claim(claim_id: int) -> dict[str, Any]:
        """Approve a bot-token claim so the bot can collect its token once."""
        return db.resolve_claim(claim_id, "approved", admin_digest=admin_digest)

    @tool
    def reject_claim(claim_id: int) -> dict[str, Any]:
        """Reject a bot-token claim and leave the record without a token."""
        return db.resolve_claim(claim_id, "rejected", admin_digest=admin_digest)

    @tool
    def reissue_bot_token(agent_id: str) -> dict[str, Any]:
        """Revoke the current bot token and create a collectable replacement."""
        return db.reissue_bot_token(agent_id, admin_digest=admin_digest)

    @tool
    def revoke_bot_token(agent_id: str) -> dict[str, Any]:
        """Revoke the current bot token without issuing a replacement."""
        return db.revoke_bot_token(agent_id, admin_digest=admin_digest)

    return server


def _limit_schema(schema: dict[str, Any], limit: int, key: str) -> None:
    if schema.get("type") == "string" and limit:
        schema["maxLength"] = limit
        schema["minLength"] = 1
    elif schema.get("type") == "array":
        if key in v.ROUTING_LIMITS:
            schema["maxItems"] = v.ROUTING_LIMITS[key]
        else:
            schema["maxItems"] = v.MAX_DATA_CLASSES if key == "data_classes" else v.MAX_ITEMS
        if limit and schema.get("items", {}).get("type") == "string":
            schema["items"]["maxLength"] = limit
    elif schema.get("type") == "integer":
        if key == "count":
            schema.update(minimum=1, maximum=v.MAX_COUNT)
        elif key in {"days", "since"}:
            schema.update(minimum=1, maximum=v.MAX_DAYS)
        elif key in {"change_id", "claim_id"}:
            schema.update(minimum=1, maximum=1_000_000_000)
    elif schema.get("type") == "number" and key in {
        "threshold", "merge_threshold", "extend_threshold", "match_threshold",
    }:
        schema.update(minimum=0, maximum=1)


__all__ = ["create_server", "protect_logging"]

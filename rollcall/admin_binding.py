"""Optional binding of admin tools to declared admin bot ids."""
from __future__ import annotations

import os
import sys

from .validation import RollcallError, agent_id as parse_agent_id

_WARNED = False


def parse_admin_agent_ids(raw: str | None) -> tuple[str, ...]:
    if raw is None:
        return ()
    ids = []
    seen = set()
    for part in raw.split(","):
        value = part.strip()
        if not value:
            continue
        parsed = parse_agent_id(value)
        if parsed not in seen:
            ids.append(parsed)
            seen.add(parsed)
    return tuple(ids)


def admin_agent_ids() -> tuple[str, ...]:
    return parse_admin_agent_ids(os.environ.get("ADMIN_AGENT_IDS"))


def warn_if_unbound() -> None:
    global _WARNED
    if _WARNED or admin_agent_ids():
        return
    _WARNED = True
    print(
        "rollcall: ADMIN_AGENT_IDS is unset; admin tools are not bound to an admin bot id.",
        file=sys.stderr,
    )


def check_admin_caller(
    *,
    tool: str,
    caller_agent_id: str | None,
    bound_agent_id: str | None,
    allowed_ids: tuple[str, ...] | None = None,
) -> str | None:
    """Return an error message when the admin call must be refused, else None."""
    allowed = admin_agent_ids() if allowed_ids is None else allowed_ids
    if not allowed:
        return None
    if not bound_agent_id:
        return "This admin credential is not bound to an admin bot id."
    if bound_agent_id not in allowed:
        return "This admin credential is bound to an id that is not in ADMIN_AGENT_IDS."
    if caller_agent_id is None or caller_agent_id == "":
        return "caller_agent_id is required for admin tools when ADMIN_AGENT_IDS is set."
    try:
        declared = parse_agent_id(caller_agent_id)
    except RollcallError:
        return "caller_agent_id is not an allowed admin bot."
    if declared not in allowed:
        return "caller_agent_id is not an allowed admin bot."
    if declared != bound_agent_id:
        return "caller_agent_id does not match the credential binding."
    return None

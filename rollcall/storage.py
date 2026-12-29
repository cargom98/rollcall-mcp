"""Shared SQLite storage. Every operation opens its own connection."""
from __future__ import annotations

import fcntl
import json
import math
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import admin_keys
from .admin_keys import AdminKeys
from . import validation as v
from .similarity import blast, blast_weights, overlaps, route
from .validation import RollcallError

DEFAULT_DB = Path("/workspace/rollcall-data/rollcall.db")
BUSY_TIMEOUT_MS = 10_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    owner TEXT NOT NULL,
    section TEXT NOT NULL,
    connectors TEXT NOT NULL,
    accounts TEXT NOT NULL,
    routines TEXT NOT NULL,
    data_classes TEXT NOT NULL,
    can_send_external INTEGER NOT NULL CHECK (can_send_external IN (0, 1)),
    can_spend INTEGER NOT NULL CHECK (can_spend IN (0, 1)),
    review_by TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'rejected', 'retired')),
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_heartbeat TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor_role TEXT NOT NULL CHECK (actor_role IN ('agent', 'admin')),
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL,
    changes TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_log_agent ON audit_log(agent_id, id);
CREATE TABLE IF NOT EXISTS admin_keys (
    label TEXT PRIMARY KEY NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('read', 'manage')),
    key_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS usage (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    connector TEXT NOT NULL,
    tool TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    first_used TEXT NOT NULL,
    last_used TEXT NOT NULL,
    PRIMARY KEY (agent_id, connector, tool)
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
"""

AGENT_COLUMNS = (
    "agent_id", "name", "purpose", "owner", "section", "connectors", "accounts",
    "routines", "data_classes", "can_send_external", "can_spend", "review_by",
    "status", "registered_at", "updated_at", "last_heartbeat",
)


def database_path() -> Path:
    configured = os.environ.get("ROLLCALL_DB")
    if configured is None:
        return DEFAULT_DB
    if not configured.strip():
        raise RollcallError("ROLLCALL_DB must not be empty.")
    return Path(configured).expanduser()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _encode(key: str, value: Any) -> Any:
    if key in v.LIST_FIELDS:
        return _dump(value)
    if key in ("can_send_external", "can_spend"):
        return int(value)
    return value


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    for key in v.LIST_FIELDS:
        result[key] = json.loads(result[key])
    for key in ("can_send_external", "can_spend"):
        result[key] = bool(result[key])
    return result


def _secure_file(path: Path) -> None:
    # Closing a separate descriptor can release SQLite's POSIX locks on the file.
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise RollcallError("Database path must be a regular file owned by the current user.")
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.chmod(path, 0o600, follow_symlinks=False)


def _make_parents(parent: Path) -> None:
    missing = []
    current = parent
    while not os.path.lexists(current):
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            os.mkdir(directory, 0o700)
            os.chmod(directory, 0o700, follow_symlinks=False)
        except FileExistsError:
            pass


class Store(AdminKeys):
    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        chosen = Path(path).expanduser() if path is not None else database_path()
        if str(chosen) == ":memory:":
            raise RollcallError("rollcall requires a file-backed database.")
        self.path = Path(os.path.abspath(chosen))
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._initialize()

    def now(self) -> datetime:
        return self.clock().astimezone(timezone.utc)

    def stamp(self) -> str:
        return self.now().isoformat(timespec="microseconds")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA foreign_keys = ON")
            return conn
        except BaseException:
            conn.close()
            raise

    def _initialize(self) -> None:
        parent = self.path.parent
        _make_parents(parent)
        try:
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise RollcallError("Database directory must be a directory, not a symbolic link.") from None
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid():
                raise RollcallError("Database directory must be owned by the current user.")
            if stat.S_IMODE(info.st_mode) != 0o700:
                if self.path == DEFAULT_DB:
                    os.fchmod(fd, 0o700)
                else:
                    raise RollcallError(
                        "The database directory must have permission 0700. "
                        "Use a dedicated private directory for ROLLCALL_DB."
                    )
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                try:
                    db_fd = os.open(
                        self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                    )
                except FileExistsError:
                    pass
                else:
                    try:
                        os.fchmod(db_fd, 0o600)
                    finally:
                        os.close(db_fd)
                self._secure_files()
                conn = self._connect()
                try:
                    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
                    while True:
                        try:
                            row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
                            if row[0].lower() != "wal":
                                raise RollcallError("Unable to enable SQLite WAL mode.")
                            break
                        except sqlite3.OperationalError as exc:
                            if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                                raise
                            time.sleep(0.05)
                    conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
                    self._secure_files()
                finally:
                    conn.close()
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _secure_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            _secure_file(Path(str(self.path) + suffix))

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @staticmethod
    def _get(conn: sqlite3.Connection, aid: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (aid,)).fetchone()
        if row is None:
            raise RollcallError("Agent is not registered.")
        return _decode(row)

    @staticmethod
    def _all(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return [_decode(r) for r in conn.execute("SELECT * FROM agents ORDER BY section, name, agent_id")]

    @staticmethod
    def _audit(conn, timestamp, actor, aid, action, changes) -> None:
        conn.execute(
            "INSERT INTO audit_log(timestamp, actor_role, agent_id, action, changes) VALUES (?, ?, ?, ?, ?)",
            (timestamp, actor, aid, action, _dump(changes)),
        )

    def _apply(self, conn, old, fields, actor: str, action: str) -> dict[str, Any]:
        changes = {
            k: {"old": old[k], "new": value}
            for k, value in fields.items()
            if old[k] != value
        }
        if not changes:
            return old
        stamp = self.stamp()
        values = dict(fields)
        if action != "heartbeat":
            values["updated_at"] = stamp
        assignments = ", ".join(f"{key} = ?" for key in values)
        conn.execute(
            f"UPDATE agents SET {assignments} WHERE agent_id = ?",
            [*[_encode(k, value) for k, value in values.items()], old["agent_id"]],
        )
        self._audit(conn, stamp, actor, old["agent_id"], action, changes)
        return self._get(conn, old["agent_id"])

    def register(self, aid: str, fields: dict[str, Any]) -> dict[str, Any]:
        aid = v.agent_id(aid)
        data = v.profile_fields(fields)
        missing = [k for k in v.REQUIRED_FIELDS if k not in data]
        if missing:
            raise RollcallError(f"Missing required fields: {', '.join(missing)}.")
        with self.transaction(write=True) as conn:
            row = conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (aid,)).fetchone()
            if row:
                old = self._get(conn, aid)
                record = self._apply(conn, old, data, "agent", "register_update")
                return {"created": False, "agent": record}

            stamp = self.stamp()
            profile: dict[str, Any] = {
                "connectors": [],
                "accounts": [],
                "routines": [],
                "data_classes": [],
                "can_send_external": False,
                "can_spend": False,
                "review_by": (self.now().date() + timedelta(days=90)).isoformat(),
            }
            profile.update(data)
            profile = v.validate_full_profile(profile)
            record = {
                "agent_id": aid,
                **profile,
                "status": "pending",
                "registered_at": stamp,
                "updated_at": stamp,
                "last_heartbeat": stamp,
            }
            placeholders = ", ".join("?" for _ in AGENT_COLUMNS)
            conn.execute(
                f"INSERT INTO agents ({', '.join(AGENT_COLUMNS)}) VALUES ({placeholders})",
                [_encode(k, record[k]) for k in AGENT_COLUMNS],
            )
            self._audit(
                conn, stamp, "agent", aid, "create",
                {k: {"old": None, "new": record[k]} for k in AGENT_COLUMNS},
            )
            return {"created": True, "agent": self._get(conn, aid)}

    def update(self, aid: str, fields: dict[str, Any]) -> dict[str, Any]:
        aid = v.agent_id(aid)
        data = v.profile_fields(fields)
        if not data:
            raise RollcallError("Provide at least one field to update.")
        with self.transaction(write=True) as conn:
            return self._apply(conn, self._get(conn, aid), data, "agent", "update")

    def heartbeat(self, aid: str) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction(write=True) as conn:
            record = self._apply(
                conn, self._get(conn, aid), {"last_heartbeat": self.stamp()}, "agent", "heartbeat"
            )
            return {
                "agent_id": aid,
                "status": record["status"],
                "last_heartbeat": record["last_heartbeat"],
            }

    def report_usage(self, aid: str, connector: str, tool: str, count: int = 1) -> dict[str, Any]:
        aid = v.agent_id(aid)
        connector = v.text(connector, "connector")
        tool = v.text(tool, "tool")
        count = v.integer(count, "count", 1, v.MAX_COUNT)
        with self.transaction(write=True) as conn:
            self._get(conn, aid)
            stamp = self.stamp()
            conn.execute(
                """
                INSERT INTO usage(agent_id, connector, tool, count, first_used, last_used)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id, connector, tool) DO UPDATE SET
                    count = usage.count + excluded.count,
                    last_used = excluded.last_used
                """,
                (aid, connector, tool, count, stamp, stamp),
            )
            row = conn.execute(
                "SELECT * FROM usage WHERE agent_id = ? AND connector = ? AND tool = ?",
                (aid, connector, tool),
            ).fetchone()
            return dict(row)

    def set_status(self, aid: str, status: str, *, admin_digest: str | None = None) -> dict[str, Any]:
        aid = v.agent_id(aid)
        if status not in ("active", "rejected", "retired"):
            raise RollcallError("Invalid admin status.")
        action = {"active": "approve", "rejected": "reject", "retired": "retire"}[status]
        with self.transaction(write=True) as conn:
            if admin_digest is not None:
                match, error = admin_keys.verify(conn, admin_digest)
                if error:
                    raise RollcallError(error)
                if match["scope"] != "manage":
                    raise RollcallError("This admin key does not permit this tool.")
            return self._apply(conn, self._get(conn, aid), {"status": status}, "admin", action)

    def get(self, aid: str) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction() as conn:
            return self._get(conn, aid)

    def detail(self, aid: str) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction() as conn:
            record = self._get(conn, aid)
            usage = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM usage WHERE agent_id = ? ORDER BY connector, tool", (aid,)
                )
            ]
            audit = []
            for r in conn.execute(
                "SELECT * FROM audit_log WHERE agent_id = ? ORDER BY id DESC LIMIT 100", (aid,)
            ):
                item = dict(r)
                item["changes"] = json.loads(item["changes"])
                audit.append(item)
            return {"agent": record, "usage": usage, "recent_audit": audit}

    def list_agents(self, status: str | None = None, section: str | None = None) -> list[dict[str, Any]]:
        clauses = []
        params: list[str] = []
        if status is not None:
            params.append(v.choice(status, "status", v.STATUSES))
            clauses.append("status = ?")
        if section is not None:
            params.append(v.text(section, "section"))
            clauses.append("section = ? COLLATE NOCASE")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM agents" + where + " ORDER BY section, name, agent_id", params
            )
            return [_decode(r) for r in rows]

    def who_handles(self, request: str) -> dict[str, Any]:
        request = v.text(request, "request")
        return {"matches": route(self.list_agents(status="active"), request)}

    def find_overlaps(self, threshold: float = 0.5) -> dict[str, Any]:
        if (
            type(threshold) not in (int, float)
            or not math.isfinite(threshold)
            or not 0 <= threshold <= 1
        ):
            raise RollcallError("threshold: must be a number from 0 to 1.")
        return {
            "threshold": float(threshold),
            "formula": "0.7 * purpose TF-IDF cosine + 0.3 * Jaccard of connectors and accounts",
            "overlaps": overlaps(self.list_agents(), float(threshold)),
        }

    def access_vs_use(self, days: int = 30) -> dict[str, Any]:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        cutoff = (self.now() - timedelta(days=days)).isoformat(timespec="microseconds")
        with self.transaction() as conn:
            agents = self._all(conn)
            usage = [dict(r) for r in conn.execute(
                "SELECT * FROM usage WHERE last_used >= ? ORDER BY agent_id, connector, tool",
                (cutoff,),
            )]
        by_agent: dict[str, list[dict[str, Any]]] = {}
        for item in usage:
            by_agent.setdefault(item["agent_id"], []).append(item)

        results = []
        for agent in agents:
            if agent["status"] in ("retired", "rejected"):
                continue
            declared: dict[str, str] = {}
            for c in agent["connectors"]:
                declared.setdefault(c.casefold(), c)
            used: dict[str, str] = {}
            for item in by_agent.get(agent["agent_id"], []):
                used.setdefault(item["connector"].casefold(), item["connector"])
            unused = sorted(declared[k] for k in declared.keys() - used.keys())
            undeclared = sorted(used[k] for k in used.keys() - declared.keys())
            flags = [{"type": "unused_declared_connector", "connector": c} for c in unused]
            flags += [{"type": "undeclared_connector_usage", "connector": c} for c in undeclared]
            results.append({
                "agent_id": agent["agent_id"],
                "name": agent["name"],
                "status": agent["status"],
                "unused_declared_connectors": unused,
                "undeclared_connector_usage": undeclared,
                "flags": flags,
            })
        return {
            "days": days,
            "since": cutoff,
            "flagged_agents": sum(bool(r["flags"]) for r in results),
            "agents": results,
        }

    def stale_agents(self, days: int = 14) -> dict[str, Any]:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        now = self.now()
        cutoff = now - timedelta(days=days)
        results = []
        for agent in self.list_agents():
            if agent["status"] == "retired":
                continue
            reasons = []
            if datetime.fromisoformat(agent["last_heartbeat"]) < cutoff:
                reasons.append("stale_heartbeat")
            if agent["review_by"] < now.date().isoformat():
                reasons.append("review_overdue")
            if reasons:
                results.append({
                    "agent_id": agent["agent_id"],
                    "name": agent["name"],
                    "owner": agent["owner"],
                    "section": agent["section"],
                    "status": agent["status"],
                    "last_heartbeat": agent["last_heartbeat"],
                    "review_by": agent["review_by"],
                    "reasons": reasons,
                })
        return {"days": days, "agents": results}

    def blast_radius(self) -> dict[str, Any]:
        agents = [blast(a) for a in self.list_agents() if a["status"] in ("pending", "active")]
        agents.sort(key=lambda a: (-a["score"], a["agent_id"]))
        return {"weights": blast_weights(), "agents": agents}

    def export(self, format: str = "json") -> str:
        v.choice(format, "format", ("md", "json"))
        agents = self.list_agents()
        generated = self.stamp()
        if format == "json":
            return json.dumps({"generated_at": generated, "agents": agents}, ensure_ascii=False, indent=2)
        return markdown(agents, generated)


def _cell(value: Any) -> str:
    if isinstance(value, bool):
        value = "yes" if value else "no"
    elif isinstance(value, list):
        value = "; ".join(
            f'{x["name"]} ({x["schedule"]})' if isinstance(x, dict) else str(x)
            for x in value
        )
    text = str(value)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in ("\\", chr(96), "*", "_", "[", "]", "|"):
        text = text.replace(char, "\\" + char)
    return " ".join(text.splitlines())


def markdown(agents: list[dict[str, Any]], generated: str) -> str:
    columns = [
        ("agent_id", "Agent ID"), ("name", "Name"), ("section", "Section"),
        ("owner", "Owner"), ("status", "Status"), ("purpose", "Purpose"),
        ("connectors", "Connectors"), ("accounts", "Accounts"),
        ("routines", "Routines"), ("data_classes", "Data classes"),
        ("can_send_external", "Sends externally"), ("can_spend", "Spends money"),
        ("review_by", "Review by"), ("last_heartbeat", "Last heartbeat"),
    ]
    lines = [
        "# rollcall agent inventory",
        "",
        f"Generated: {generated}",
        "",
        "| " + " | ".join(title for _, title in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for agent in agents:
        lines.append("| " + " | ".join(_cell(agent[key]) for key, _ in columns) + " |")
    return "\n".join(lines) + "\n"

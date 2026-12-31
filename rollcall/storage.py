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
from . import bot_tokens
from . import validation as v
from . import embeddings
from . import routing_index
from .matching import quality_hints, rank, stale_days
from . import precheck
from .similarity import blast, blast_weights, overlaps, route, tokenize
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
    revoked_at TEXT,
    agent_id TEXT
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
CREATE TABLE IF NOT EXISTS embedding_cache (
    model TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    vector BLOB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (model, content_hash)
);
CREATE TABLE IF NOT EXISTS route_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    request TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('mine', 'not_mine', 'partial')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS route_feedback_agent ON route_feedback(agent_id, created_at);
CREATE TABLE IF NOT EXISTS usage_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    connector TEXT NOT NULL,
    tool TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'error')),
    error_kind TEXT,
    reported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_outcomes_agent ON usage_outcomes(agent_id, reported_at);
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TABLE IF NOT EXISTS pending_agent_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    requested_by TEXT NOT NULL,
    changes TEXT NOT NULL,
    proposed TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
    resolved_at TEXT,
    resolved_by TEXT
);
CREATE INDEX IF NOT EXISTS pending_agent_changes_status ON pending_agent_changes(status, id);
CREATE INDEX IF NOT EXISTS pending_agent_changes_agent ON pending_agent_changes(agent_id, status);
""" + routing_index.SCHEMA

AGENT_COLUMNS = (
    "agent_id", "name", "purpose", "owner", "section", "connectors", "accounts",
    "routines", "data_classes", "can_send_external", "can_spend", "review_by",
    "status", "registered_at", "updated_at", "last_heartbeat",
    "example_requests", "keywords", "does_not_handle",
)

# Additive migrations for databases created by earlier versions. Each step checks
# the current schema first, so running it again changes nothing.
ADDED_AGENT_COLUMNS = ("example_requests", "keywords", "does_not_handle")


TOKEN_AGENT_COLUMNS = (
    "bot_token_hash", "bot_token_issued_at", "bot_token_revoked_at",
    "bot_token_last_used_at", "bot_token_expires_at",
)


def _backup_before_token_migration(conn: sqlite3.Connection, path: Path) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
    if "bot_token_hash" in existing:
        return
    try:
        count = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    except sqlite3.Error:
        return
    if not count:
        return
    backup_dir = path.parent / "backups"
    try:
        backup_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(backup_dir, 0o700, follow_symlinks=False)
        dest_path = backup_dir / f"{path.name}.pre-0.6.0"
        dest = sqlite3.connect(dest_path)
        try:
            conn.backup(dest)
        finally:
            dest.close()
        os.chmod(dest_path, 0o600, follow_symlinks=False)
    except OSError:
        # Migration still proceeds; the owner can restore from an earlier copy.
        return


def _migrate(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
    for column in ADDED_AGENT_COLUMNS:
        if column not in existing:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT NOT NULL DEFAULT '[]'")
    existing = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
    for column in TOKEN_AGENT_COLUMNS:
        if column not in existing:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "bot_claims" not in tables:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL REFERENCES agents(agent_id),
                note TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('claim', 'reissue')),
                status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'collected')),
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                resolved_by TEXT,
                collected_at TEXT,
                claim_secret_hash TEXT,
                verification_code TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS bot_claims_status ON bot_claims(status, id)")
        conn.execute("CREATE INDEX IF NOT EXISTS bot_claims_agent ON bot_claims(agent_id, status)")
    claim_columns = {row[1] for row in conn.execute("PRAGMA table_info(bot_claims)")}
    if claim_columns:
        if "claim_secret_hash" not in claim_columns:
            conn.execute("ALTER TABLE bot_claims ADD COLUMN claim_secret_hash TEXT")
        if "verification_code" not in claim_columns:
            conn.execute("ALTER TABLE bot_claims ADD COLUMN verification_code TEXT")
        conn.execute(
            """
            UPDATE bot_claims
            SET status = 'rejected', resolved_at = COALESCE(resolved_at, created_at), resolved_by = 'admin'
            WHERE status IN ('pending', 'approved') AND (claim_secret_hash IS NULL OR claim_secret_hash = '')
            """
        )
    if "pending_agent_changes" not in tables:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_agent_changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL REFERENCES agents(agent_id),
                requested_by TEXT NOT NULL,
                changes TEXT NOT NULL,
                proposed TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
                resolved_at TEXT,
                resolved_by TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS pending_agent_changes_status ON pending_agent_changes(status, id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS pending_agent_changes_agent ON pending_agent_changes(agent_id, status)"
        )
    if "admin_keys" in tables:
        key_columns = {row[1] for row in conn.execute("PRAGMA table_info(admin_keys)")}
        if "agent_id" not in key_columns:
            conn.execute("ALTER TABLE admin_keys ADD COLUMN agent_id TEXT")
    existing = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
    for column in ("bot_token_last_used_at", "bot_token_expires_at"):
        if column not in existing:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "bot_claims" in tables:
        # Retired agents from earlier versions may still hold a token or an
        # uncollected claim. Close those leftovers without touching live rows.
        conn.execute(
            """
            UPDATE agents
            SET bot_token_hash = NULL,
                bot_token_revoked_at = COALESCE(bot_token_revoked_at, updated_at),
                bot_token_expires_at = NULL
            WHERE status = 'retired'
              AND bot_token_hash IS NOT NULL
              AND bot_token_hash != ''
            """
        )
        conn.execute(
            """
            UPDATE bot_claims
            SET status = 'rejected',
                resolved_at = COALESCE(resolved_at, created_at),
                resolved_by = COALESCE(resolved_by, 'admin')
            WHERE status IN ('pending', 'approved')
              AND agent_id IN (SELECT agent_id FROM agents WHERE status = 'retired')
            """
        )
    routing_index.ensure_schema(conn)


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
    for key in TOKEN_AGENT_COLUMNS:
        result.pop(key, None)
    for key in v.LIST_FIELDS:
        result[key] = json.loads(result[key]) if result.get(key) is not None else []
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
                    # Backup before the write transaction. sqlite3_backup can stall
                    # if the source connection already holds BEGIN IMMEDIATE.
                    _backup_before_token_migration(conn, self.path)
                    conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        _migrate(conn)
                        conn.execute("COMMIT")
                    except BaseException:
                        conn.execute("ROLLBACK")
                        raise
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
        record = self._get(conn, old["agent_id"])
        if action != "heartbeat":
            routing_index.index_agent(conn, record, stamp)
        return record

    @staticmethod
    def _diff(old: dict[str, Any], fields: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {
            k: {"old": old[k], "new": value}
            for k, value in fields.items()
            if old[k] != value
        }

    def _queue_change(
        self, conn, old: dict[str, Any], fields: dict[str, Any], actor: str, action: str
    ) -> dict[str, Any]:
        changes = self._diff(old, fields)
        if not changes:
            return {"queued": False, "agent": old, "quality_hints": quality_hints(old)}
        stamp = self.stamp()
        conn.execute(
            """
            UPDATE pending_agent_changes
            SET status = 'superseded', resolved_at = ?, resolved_by = ?
            WHERE agent_id = ? AND status = 'pending'
            """,
            (stamp, actor, old["agent_id"]),
        )
        cursor = conn.execute(
            """
            INSERT INTO pending_agent_changes(agent_id, requested_by, changes, proposed, created_at, status)
            VALUES (?, ?, ?, ?, ?, 'pending')
            """,
            (old["agent_id"], actor, _dump(changes), _dump(fields), stamp),
        )
        self._audit(conn, stamp, actor, old["agent_id"], "queue_change", {"action": action, "changes": changes})
        return {
            "queued": True,
            "change_id": cursor.lastrowid,
            "agent_id": old["agent_id"],
            "status": old["status"],
            "changes": changes,
        }

    def register(
        self,
        aid: str,
        fields: dict[str, Any],
        *,
        actor: str = "agent",
        lock_active: bool = False,
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        if "status" in fields:
            raise RollcallError("status: only the owner can change status.")
        data = v.profile_fields(fields)
        missing = [k for k in v.REQUIRED_FIELDS if k not in data]
        if missing:
            raise RollcallError(f"Missing required fields: {', '.join(missing)}.")
        with self.transaction(write=True) as conn:
            row = conn.execute("SELECT 1 FROM agents WHERE agent_id = ?", (aid,)).fetchone()
            if row:
                old = self._get(conn, aid)
                if lock_active and old["status"] == "active":
                    return self._queue_change(conn, old, data, actor, "register_update")
                record = self._apply(conn, old, data, actor, "register_update")
                return {"created": False, "agent": record, "quality_hints": quality_hints(record)}

            stamp = self.stamp()
            profile: dict[str, Any] = {
                "connectors": [],
                "accounts": [],
                "routines": [],
                "data_classes": [],
                "example_requests": [],
                "keywords": [],
                "does_not_handle": [],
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
                conn, stamp, actor, aid, "create",
                {k: {"old": None, "new": record[k]} for k in AGENT_COLUMNS},
            )
            routing_index.index_agent(conn, record, stamp)
            token = self._issue_token(conn, aid, stamp, actor)
            record = self._get(conn, aid)
            return {
                "created": True,
                "agent": record,
                "quality_hints": quality_hints(record),
                "bot_token": token,
                "bot_token_notice": bot_tokens.SAVE_NOTICE,
            }

    def update(
        self,
        aid: str,
        fields: dict[str, Any],
        *,
        actor: str = "agent",
        lock_active: bool = False,
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        if "status" in fields:
            raise RollcallError("status: only the owner can change status.")
        data = v.profile_fields(fields)
        if not data:
            raise RollcallError("Provide at least one field to update.")
        with self.transaction(write=True) as conn:
            current = self._get(conn, aid)
            if lock_active and current["status"] == "active":
                return self._queue_change(conn, current, data, actor, "update")
            record = self._apply(conn, current, data, actor, "update")
            return {**record, "quality_hints": quality_hints(record)}

    def heartbeat(self, aid: str, *, actor: str = "agent") -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction(write=True) as conn:
            record = self._apply(
                conn, self._get(conn, aid), {"last_heartbeat": self.stamp()}, actor, "heartbeat"
            )
            return {
                "agent_id": aid,
                "status": record["status"],
                "last_heartbeat": record["last_heartbeat"],
            }

    def report_usage(
        self,
        aid: str,
        connector: str,
        tool: str,
        count: int = 1,
        outcome: str | None = None,
        error_kind: str | None = None,
        *,
        actor: str = "agent",
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        connector = v.text(connector, "connector")
        tool = v.text(tool, "tool")
        count = v.integer(count, "count", 1, v.MAX_COUNT)
        if outcome is not None:
            outcome = v.choice(outcome, "outcome", ("ok", "error"))
        if error_kind is not None:
            error_kind = v.text(error_kind, "error_kind")
            if outcome != "error":
                raise RollcallError("error_kind: only allowed when outcome is error.")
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
            if outcome is not None:
                conn.execute(
                    """
                    INSERT INTO usage_outcomes(agent_id, connector, tool, count, outcome, error_kind, reported_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (aid, connector, tool, count, outcome, error_kind, stamp),
                )
                self._audit(
                    conn, stamp, actor, aid, "report_usage",
                    {"connector": connector, "tool": tool, "count": count,
                     "outcome": outcome, "error_kind": error_kind},
                )
            row = conn.execute(
                "SELECT * FROM usage WHERE agent_id = ? AND connector = ? AND tool = ?",
                (aid, connector, tool),
            ).fetchone()
            result = dict(row)
            if outcome is not None:
                result["outcome"] = outcome
                result["error_kind"] = error_kind
            return result

    def set_status(self, aid: str, status: str, *, admin_digest: str | None = None) -> dict[str, Any]:
        aid = v.agent_id(aid)
        if status not in ("active", "rejected", "retired"):
            raise RollcallError("Invalid admin status.")
        action = {"active": "approve", "rejected": "reject", "retired": "retire"}[status]
        with self.transaction(write=True) as conn:
            self._require_manage(conn, admin_digest)
            record = self._apply(conn, self._get(conn, aid), {"status": status}, "admin", action)
            if status == "retired":
                self._close_retired_identity(conn, aid)
            return record

    def _require_manage(self, conn, admin_digest: str | None) -> None:
        if admin_digest is None:
            return
        match, error = admin_keys.verify(conn, admin_digest)
        if error:
            raise RollcallError(error)
        if match["scope"] != "manage":
            raise RollcallError("This admin key does not permit this tool.")

    def list_pending_changes(self, status: str = "pending") -> list[dict[str, Any]]:
        wanted = v.choice(status, "status", ("pending", "approved", "rejected", "superseded"))
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, agent_id, requested_by, changes, proposed, created_at, status, resolved_at, resolved_by
                FROM pending_agent_changes WHERE status = ? ORDER BY id
                """,
                (wanted,),
            )
            result = []
            for row in rows:
                item = dict(row)
                item["changes"] = json.loads(item["changes"])
                item["proposed"] = json.loads(item["proposed"])
                result.append(item)
            return result

    def resolve_pending_change(
        self,
        change_id: int,
        decision: str,
        *,
        admin_digest: str | None = None,
    ) -> dict[str, Any]:
        change_id = v.integer(change_id, "change_id", 1, 1_000_000_000)
        if decision not in ("approved", "rejected"):
            raise RollcallError("Invalid pending-change decision.")
        with self.transaction(write=True) as conn:
            self._require_manage(conn, admin_digest)
            row = conn.execute(
                "SELECT * FROM pending_agent_changes WHERE id = ?", (change_id,)
            ).fetchone()
            if row is None:
                raise RollcallError("Pending change was not found.")
            if row["status"] != "pending":
                raise RollcallError("Pending change is already resolved.")
            stamp = self.stamp()
            changes = json.loads(row["changes"])
            if decision == "rejected":
                conn.execute(
                    """
                    UPDATE pending_agent_changes
                    SET status = 'rejected', resolved_at = ?, resolved_by = 'admin'
                    WHERE id = ?
                    """,
                    (stamp, change_id),
                )
                self._audit(
                    conn, stamp, "admin", row["agent_id"], "reject_change",
                    {"change_id": change_id, "changes": changes},
                )
                return {"change_id": change_id, "status": "rejected", "agent_id": row["agent_id"]}
            proposed = json.loads(row["proposed"])
            record = self._apply(conn, self._get(conn, row["agent_id"]), proposed, "admin", "approve_change")
            conn.execute(
                """
                UPDATE pending_agent_changes
                SET status = 'approved', resolved_at = ?, resolved_by = 'admin'
                WHERE id = ?
                """,
                (stamp, change_id),
            )
            return {"change_id": change_id, "status": "approved", "agent": record}

    def get(self, aid: str) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction() as conn:
            return self._get(conn, aid)

    def my_record(self, aid: str) -> dict[str, Any]:
        record = self.get(aid)
        return {**record, "quality_hints": quality_hints(record)}

    def _token_expires_at(self) -> str | None:
        days = bot_tokens.token_ttl_days()
        if not days:
            return None
        return (self.now() + timedelta(days=days)).isoformat(timespec="microseconds")

    def _issue_token(self, conn, aid: str, stamp: str, actor: str) -> str:
        token = bot_tokens.generate_token()
        conn.execute(
            """
            UPDATE agents
            SET bot_token_hash = ?, bot_token_issued_at = ?, bot_token_revoked_at = NULL,
                bot_token_last_used_at = NULL, bot_token_expires_at = ?
            WHERE agent_id = ?
            """,
            (bot_tokens.hash_token(token), stamp, self._token_expires_at(), aid),
        )
        self._audit(conn, stamp, actor, aid, "bot_token_issue", {"issued": True})
        return token

    def _close_retired_identity(self, conn, aid: str) -> None:
        stamp = self.stamp()
        row = conn.execute(
            "SELECT bot_token_hash FROM agents WHERE agent_id = ?", (aid,)
        ).fetchone()
        had_token = bool(row and row["bot_token_hash"])
        if had_token:
            conn.execute(
                """
                UPDATE agents
                SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL
                WHERE agent_id = ?
                """,
                (stamp, aid),
            )
        conn.execute(
            """
            UPDATE bot_claims
            SET status = 'rejected', resolved_at = ?, resolved_by = 'admin'
            WHERE agent_id = ? AND status IN ('pending', 'approved')
            """,
            (stamp, aid),
        )

    def _token_hash(self, conn, aid: str) -> str | None:
        row = conn.execute(
            "SELECT bot_token_hash FROM agents WHERE agent_id = ?", (aid,)
        ).fetchone()
        if row is None:
            return None
        return row["bot_token_hash"]

    def authorize_bot_token(
        self,
        aid: str,
        token: str | None,
        tool: str,
        *,
        actor: str = "agent",
        allow_missing_agent: bool = False,
    ) -> None:
        aid = v.agent_id(aid)
        parsed = None
        invalid = False
        if token is not None:
            try:
                parsed = bot_tokens.parse_token(token)
            except RollcallError:
                invalid = True
        with self.transaction(write=True) as conn:
            row = conn.execute(
                """
                SELECT bot_token_hash, bot_token_revoked_at, bot_token_expires_at
                FROM agents WHERE agent_id = ?
                """,
                (aid,),
            ).fetchone()
            if row is None:
                if allow_missing_agent:
                    return
                raise RollcallError("Agent is not registered.")
            stored = row["bot_token_hash"]
            revoked = row["bot_token_revoked_at"]
            reason = None
            if stored:
                if parsed is None:
                    reason = "missing" if not invalid else "mismatch"
                elif not bot_tokens.tokens_match(parsed, stored):
                    reason = "mismatch"
                elif row["bot_token_expires_at"] and datetime.fromisoformat(row["bot_token_expires_at"]) <= self.now():
                    reason = "expired"
            elif revoked or bot_tokens.require_bot_tokens():
                reason = "unclaimed" if parsed is None and not invalid else "mismatch"
            if reason is None:
                if stored and parsed is not None:
                    conn.execute(
                        "UPDATE agents SET bot_token_last_used_at = ? WHERE agent_id = ?",
                        (self.stamp(), aid),
                    )
                return
            self._audit(
                conn, self.stamp(), actor, aid, "bot_token",
                {"decision": "denied_bot_token", "tool": tool, "reason": reason},
            )
        raise RollcallError("bot_token is required and must match this agent.")

    def agent_exists(self, aid: str) -> bool:
        aid = v.agent_id(aid)
        with self.transaction() as conn:
            return conn.execute(
                "SELECT 1 FROM agents WHERE agent_id = ?", (aid,)
            ).fetchone() is not None

    def claim_agent(self, aid: str, note: str, *, actor: str = "agent") -> dict[str, Any]:
        aid = v.agent_id(aid)
        note = v.text(note, "note")
        with self.transaction(write=True) as conn:
            self._get(conn, aid)
            if self._token_hash(conn, aid):
                raise RollcallError("This agent already has a bot token.")
            open_count = conn.execute(
                """
                SELECT COUNT(*) FROM bot_claims
                WHERE agent_id = ? AND status IN ('pending', 'approved')
                """,
                (aid,),
            ).fetchone()[0]
            if open_count >= bot_tokens.MAX_OPEN_CLAIMS:
                raise RollcallError("This agent already has the maximum number of open claims.")
            secret = bot_tokens.generate_claim_secret()
            code = bot_tokens.verification_code(secret)
            stamp = self.stamp()
            cursor = conn.execute(
                """
                INSERT INTO bot_claims(
                    agent_id, note, kind, status, created_at, claim_secret_hash, verification_code
                )
                VALUES (?, ?, 'claim', 'pending', ?, ?, ?)
                """,
                (aid, note, stamp, bot_tokens.hash_token(secret), code),
            )
            self._audit(
                conn, stamp, actor, aid, "claim_agent",
                {"claim_id": cursor.lastrowid, "kind": "claim", "verification_code": code},
            )
            return {
                "claim_id": cursor.lastrowid,
                "agent_id": aid,
                "status": "pending",
                "kind": "claim",
                "claim_secret": secret,
                "verification_code": code,
                "claim_secret_notice": bot_tokens.CLAIM_SAVE_NOTICE,
            }

    def list_claims(self, status: str = "pending") -> list[dict[str, Any]]:
        wanted = v.choice(status, "status", ("pending", "approved", "rejected", "collected"))
        with self.transaction() as conn:
            return [
                dict(r) for r in conn.execute(
                    """
                    SELECT id, agent_id, note, kind, status, verification_code,
                           created_at, resolved_at, resolved_by, collected_at
                    FROM bot_claims WHERE status = ? ORDER BY id
                    """,
                    (wanted,),
                )
            ]

    def resolve_claim(
        self,
        claim_id: int,
        decision: str,
        *,
        admin_digest: str | None = None,
    ) -> dict[str, Any]:
        claim_id = v.integer(claim_id, "claim_id", 1, 1_000_000_000)
        if decision not in ("approved", "rejected"):
            raise RollcallError("Invalid claim decision.")
        with self.transaction(write=True) as conn:
            self._require_manage(conn, admin_digest)
            row = conn.execute("SELECT * FROM bot_claims WHERE id = ?", (claim_id,)).fetchone()
            if row is None:
                raise RollcallError("Claim was not found.")
            if row["status"] != "pending":
                raise RollcallError("Claim is already resolved.")
            if decision == "approved" and self._token_hash(conn, row["agent_id"]):
                raise RollcallError("This agent already has a bot token.")
            if decision == "approved" and not row["claim_secret_hash"]:
                raise RollcallError("Claim is missing a collect secret.")
            stamp = self.stamp()
            conn.execute(
                """
                UPDATE bot_claims
                SET status = ?, resolved_at = ?, resolved_by = 'admin'
                WHERE id = ?
                """,
                (decision, stamp, claim_id),
            )
            if decision == "approved":
                conn.execute(
                    """
                    UPDATE bot_claims
                    SET status = 'rejected', resolved_at = ?, resolved_by = 'admin'
                    WHERE agent_id = ? AND id != ? AND status IN ('pending', 'approved')
                    """,
                    (stamp, row["agent_id"], claim_id),
                )
            self._audit(
                conn, stamp, "admin", row["agent_id"],
                "approve_claim" if decision == "approved" else "reject_claim",
                {"claim_id": claim_id, "kind": row["kind"]},
            )
            return {
                "claim_id": claim_id,
                "agent_id": row["agent_id"],
                "status": decision,
                "kind": row["kind"],
            }

    def collect_token(
        self, aid: str, claim_id: int, claim_secret: str | None, *, actor: str = "agent"
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        claim_id = v.integer(claim_id, "claim_id", 1, 1_000_000_000)
        parsed = None
        invalid = False
        if claim_secret is not None:
            try:
                parsed = bot_tokens.parse_claim_secret(claim_secret)
            except RollcallError:
                invalid = True
        denied = False
        collected: dict[str, Any] | None = None
        with self.transaction(write=True) as conn:
            record = self._get(conn, aid)
            if record["status"] == "retired":
                raise RollcallError("Retired agents cannot collect a bot token.")
            row = conn.execute("SELECT * FROM bot_claims WHERE id = ?", (claim_id,)).fetchone()
            stamp = self.stamp()
            reason = None
            if row is None or row["agent_id"] != aid:
                reason = "missing_claim"
            elif not row["claim_secret_hash"]:
                reason = "missing_secret"
            elif parsed is None:
                reason = "missing" if not invalid else "mismatch"
            elif not bot_tokens.tokens_match(parsed, row["claim_secret_hash"]):
                reason = "mismatch"
            elif row["status"] == "collected":
                raise RollcallError("This token was already collected.")
            elif row["status"] != "approved":
                raise RollcallError("Claim is not approved.")
            elif self._token_hash(conn, aid):
                raise RollcallError("This agent already has a bot token.")
            if reason is not None:
                self._audit(
                    conn, stamp, actor, aid, "claim_secret",
                    {"decision": "denied_claim_secret", "claim_id": claim_id, "reason": reason},
                )
                denied = True
            else:
                updated = conn.execute(
                    """
                    UPDATE bot_claims
                    SET status = 'collected', collected_at = ?
                    WHERE id = ? AND agent_id = ? AND status = 'approved'
                    """,
                    (stamp, claim_id, aid),
                )
                if updated.rowcount != 1:
                    raise RollcallError("This token was already collected.")
                token = self._issue_token(conn, aid, stamp, actor)
                self._audit(
                    conn, stamp, actor, aid, "collect_token",
                    {"claim_id": claim_id, "kind": row["kind"]},
                )
                collected = {
                    "agent_id": aid,
                    "claim_id": claim_id,
                    "bot_token": token,
                    "bot_token_notice": bot_tokens.SAVE_NOTICE,
                }
        if denied:
            raise RollcallError("claim_secret is required and must match this claim.")
        assert collected is not None
        return collected

    def reissue_bot_token(
        self, aid: str, *, admin_digest: str | None = None
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction(write=True) as conn:
            self._require_manage(conn, admin_digest)
            self._get(conn, aid)
            stamp = self.stamp()
            conn.execute(
                """
                UPDATE agents
                SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL
                WHERE agent_id = ?
                """,
                (stamp, aid),
            )
            conn.execute(
                """
                UPDATE bot_claims
                SET status = 'rejected', resolved_at = ?, resolved_by = 'admin'
                WHERE agent_id = ? AND status IN ('pending', 'approved')
                """,
                (stamp, aid),
            )
            self._audit(conn, stamp, "admin", aid, "reissue_bot_token", {"revoked": True})
            return {
                "agent_id": aid,
                "revoked": True,
                "next": "The bot must call claim_agent, wait for owner approval, then collect_token with its claim_secret.",
            }

    def revoke_bot_token(
        self, aid: str, *, admin_digest: str | None = None
    ) -> dict[str, Any]:
        aid = v.agent_id(aid)
        with self.transaction(write=True) as conn:
            self._require_manage(conn, admin_digest)
            self._get(conn, aid)
            stamp = self.stamp()
            conn.execute(
                """
                UPDATE agents
                SET bot_token_hash = NULL, bot_token_revoked_at = ?, bot_token_expires_at = NULL
                WHERE agent_id = ?
                """,
                (stamp, aid),
            )
            conn.execute(
                """
                UPDATE bot_claims
                SET status = 'rejected', resolved_at = ?, resolved_by = 'admin'
                WHERE agent_id = ? AND status IN ('pending', 'approved')
                """,
                (stamp, aid),
            )
            self._audit(conn, stamp, "admin", aid, "revoke_bot_token", {"revoked": True})
            return {"agent_id": aid, "revoked": True}

    def token_hygiene(self, days: int = 30) -> dict[str, Any]:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        now = self.now()
        cutoff = now - timedelta(days=days)
        tokens: list[dict[str, Any]] = []
        unused: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT agent_id, name, owner, section, status,
                       bot_token_hash, bot_token_issued_at, bot_token_last_used_at,
                       bot_token_expires_at
                FROM agents
                """
            )
            for row in rows:
                if row["bot_token_hash"]:
                    last_used = row["bot_token_last_used_at"]
                    issued = row["bot_token_issued_at"]
                    activity = last_used or issued
                    unused_flag = True if not activity else datetime.fromisoformat(activity) < cutoff
                    expires = row["bot_token_expires_at"]
                    item = {
                        "agent_id": row["agent_id"],
                        "name": row["name"],
                        "status": row["status"],
                        "issued_at": issued,
                        "last_used_at": last_used,
                        "expires_at": expires,
                        "unused": unused_flag,
                        "expired": bool(expires and datetime.fromisoformat(expires) <= now),
                    }
                    tokens.append(item)
                    if unused_flag:
                        unused.append(item)
                elif row["status"] == "active":
                    missing.append({
                        "agent_id": row["agent_id"],
                        "name": row["name"],
                        "owner": row["owner"],
                        "section": row["section"],
                        "status": row["status"],
                    })
        tokens.sort(key=lambda item: (item["last_used_at"] is not None, item["last_used_at"] or "", item["agent_id"]))
        unused.sort(key=lambda item: (item["last_used_at"] is not None, item["last_used_at"] or "", item["agent_id"]))
        missing.sort(key=lambda item: item["agent_id"])
        ready = not missing
        return {
            "days": days,
            "since": cutoff.isoformat(timespec="microseconds"),
            "tokens": tokens,
            "unused_tokens": unused,
            "active_without_token": missing,
            "ready_for_require_bot_tokens": ready,
            "readiness": (
                "Every active agent has a bot token. REQUIRE_BOT_TOKENS=true is safe to keep on."
                if ready
                else (
                    "Readiness check before REQUIRE_BOT_TOKENS=true: these active agents have no token "
                    "and would be locked out of writes and get_my_record."
                )
            ),
        }

    def cached_embeddings(self, model: str, hashes: list[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        if not hashes:
            return found
        with self.transaction() as conn:
            for start in range(0, len(hashes), 500):
                chunk = hashes[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in conn.execute(
                    f"SELECT content_hash, vector FROM embedding_cache WHERE model = ? AND content_hash IN ({marks})",
                    [model, *chunk],
                ):
                    found[row["content_hash"]] = embeddings.unpack(row["vector"])
        return found

    def save_embeddings(self, model: str, vectors: dict[str, list[float]]) -> None:
        stamp = self.stamp()
        with self.transaction(write=True) as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO embedding_cache(model, content_hash, vector, created_at) VALUES (?, ?, ?, ?)",
                [(model, h, embeddings.pack(vec), stamp) for h, vec in vectors.items()],
            )

    def route_feedback(self, aid: str, request: str, outcome: str, *, actor: str = "agent") -> dict[str, Any]:
        aid = v.agent_id(aid)
        request = v.text(request, "request")
        outcome = v.choice(outcome, "outcome", ("mine", "not_mine", "partial"))
        with self.transaction(write=True) as conn:
            record = self._get(conn, aid)
            stamp = self.stamp()
            cursor = conn.execute(
                "INSERT INTO route_feedback(agent_id, request, outcome, created_at) VALUES (?, ?, ?, ?)",
                (aid, request, outcome, stamp),
            )
            self._audit(
                conn, stamp, actor, aid, "route_feedback",
                {"request": request, "outcome": outcome},
            )
            return {
                "feedback_id": cursor.lastrowid,
                "agent_id": aid,
                "name": record["name"],
                "outcome": outcome,
                "recorded_at": stamp,
            }

    def _feedback(self, conn) -> list[dict[str, Any]]:
        return [
            dict(r) for r in conn.execute(
                "SELECT agent_id, request, outcome, created_at FROM route_feedback ORDER BY id"
            )
        ]

    def _health(self, conn, days: int = 7) -> dict[str, dict[str, Any]]:
        cutoff = (self.now() - timedelta(days=days)).isoformat(timespec="microseconds")
        health: dict[str, dict[str, Any]] = {}
        for row in conn.execute(
            """
            SELECT agent_id,
                   SUM(CASE WHEN outcome = 'error' THEN count ELSE 0 END) AS errors,
                   SUM(count) AS total
            FROM usage_outcomes WHERE reported_at >= ? GROUP BY agent_id
            """,
            (cutoff,),
        ):
            health[row["agent_id"]] = {"errors": row["errors"], "total": row["total"]}
        return health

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

    def summary(self, agents: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        everyone = self.list_agents() if agents is None else agents
        by_status = {status: 0 for status in v.STATUSES}
        by_section: dict[str, int] = {}
        cutoff = self.now() - timedelta(days=stale_days())
        stale = 0
        for agent in everyone:
            by_status[agent["status"]] = by_status.get(agent["status"], 0) + 1
            by_section[agent["section"]] = by_section.get(agent["section"], 0) + 1
            if agent["status"] != "retired" and datetime.fromisoformat(agent["last_heartbeat"]) < cutoff:
                stale += 1
        return {
            "total": len(everyone),
            "by_status": by_status,
            "by_section": dict(sorted(by_section.items(), key=lambda kv: kv[0].casefold())),
            "stale_count": stale,
            "stale_days": stale_days(),
            "pending_approvals": by_status.get("pending", 0),
        }

    def token_states(self) -> dict[str, str]:
        """Return issued, revoked, or none for each agent. Never returns hashes or token values."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT agent_id, bot_token_hash, bot_token_revoked_at FROM agents"
            )
            states: dict[str, str] = {}
            for row in rows:
                if row["bot_token_hash"]:
                    states[row["agent_id"]] = "issued"
                elif row["bot_token_revoked_at"]:
                    states[row["agent_id"]] = "revoked"
                else:
                    states[row["agent_id"]] = "none"
            return states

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

    def who_handles(self, request: str, mode: str = "auto") -> dict[str, Any]:
        request = v.text(request, "request")
        with self.transaction(write=True) as conn:
            routing_index.backfill(conn, self.stamp())
        with self.transaction() as conn:
            agents, stored = routing_index.load_active(conn)
            fts_hits = routing_index.fts_match(conn, tokenize(request))
            feedback = self._feedback(conn)
            health = self._health(conn)
        if mode != "lexical" and any(item.get("document") is None for item in stored.values()):
            stored = None
        return rank(
            agents, request, store=self, feedback=feedback, health=health,
            now=self.now(), mode=mode, stored=stored, fts_hits=fts_hits,
        )

    def check_new_agent(
        self,
        name: str,
        description: str,
        handles: list[str] | None = None,
        does_not_handle: list[str] | None = None,
        merge_threshold: float | None = None,
        extend_threshold: float | None = None,
        match_threshold: float | None = None,
    ) -> dict[str, Any]:
        """Read-only pre-creation check. Does not register or update any agent."""
        proposal = precheck.parse_proposal(
            name, description, handles, does_not_handle,
            merge_threshold, extend_threshold, match_threshold,
        )
        request = precheck.ranking_request(proposal)
        with self.transaction() as conn:
            agents = self._all(conn)
            feedback = self._feedback(conn)
            health = self._health(conn)
        records = {a["agent_id"]: a for a in agents if a["status"] in ("active", "pending")}
        ranked = rank(
            precheck.ranking_candidates(agents), request, store=self,
            feedback=feedback, health=health, now=self.now(),
        )
        overlap_by_id = precheck.overlap_against_proposed(agents, proposal)
        extra = []
        ranked_ids = {m["agent_id"] for m in ranked["matches"]}
        for aid, overlap in overlap_by_id.items():
            if aid in ranked_ids or overlap["score"] < proposal["extend_overlap"]:
                continue
            one = rank(
                precheck.ranking_candidates([records[aid]]), request, store=self,
                feedback=feedback, health=health, now=self.now(),
            )
            extra.extend(one["matches"])
        matches = precheck.assemble_matches(
            ranked["matches"], extra, records, overlap_by_id, proposal["extend_overlap"],
        )
        matching = ranked["matching"]
        extend_match = precheck.resolve_match_threshold(proposal["extend_match"], matching)
        decision = precheck.recommend(
            matches,
            merge_overlap=proposal["merge_overlap"],
            extend_overlap=proposal["extend_overlap"],
            extend_match=extend_match,
        )
        result = {
            "proposed": {
                "name": proposal["name"],
                "description": proposal["description"],
                "handles": proposal["handles"],
                "does_not_handle": proposal["does_not_handle"],
            },
            "matching": matching,
            "match_formula": precheck.MATCH_FORMULA,
            "overlap_formula": precheck.OVERLAP_FORMULA,
            "thresholds": {
                "merge_overlap": proposal["merge_overlap"],
                "extend_overlap": proposal["extend_overlap"],
                "extend_match": extend_match,
            },
            "matches": matches,
            **decision,
        }
        if ranked.get("matching_note"):
            result["matching_note"] = ranked["matching_note"]
        return result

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
            "overlaps": self._explain_overlaps(overlaps(self.list_agents(), float(threshold))),
        }

    def _explain_overlaps(self, pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from .similarity import tokenize

        records = {a["agent_id"]: a for a in self.list_agents()}
        for pair in pairs:
            a = records[pair["agent_a"]["agent_id"]]
            b = records[pair["agent_b"]["agent_id"]]
            pair["shared_terms"] = sorted(
                set(tokenize(a["purpose"] + " " + a["name"]))
                & set(tokenize(b["purpose"] + " " + b["name"]))
            )
            p = pair["purpose_similarity"]
            c = pair["access_jaccard"]
            names = f'{a["name"]} and {b["name"]}'
            if p >= 0.6 and c >= 0.5:
                recommendation = "merge"
                why = f"{names} describe nearly the same job and share most of their connectors and accounts."
            elif p >= 0.35 or c >= 0.5:
                recommendation = "split responsibilities"
                why = (
                    f"{names} overlap on "
                    + ("purpose" if p >= 0.35 else "access")
                    + " but not both; give each a distinct scope in its purpose and does_not_handle."
                )
            else:
                recommendation = "fine"
                why = f"{names} share little purpose or access; no change needed."
            pair["recommendation"] = recommendation
            pair["why"] = why
        return pairs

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
            actions = [
                f"Remove connector {c} from bot {agent['name']} (declared, no use in {days} days)"
                for c in unused
            ] + [
                f"Declare connector {c} on bot {agent['name']} (used but undeclared)"
                for c in undeclared
            ]
            results.append({
                "agent_id": agent["agent_id"],
                "name": agent["name"],
                "status": agent["status"],
                "unused_declared_connectors": unused,
                "undeclared_connector_usage": undeclared,
                "flags": flags,
                "actions": actions,
            })
        return {
            "days": days,
            "since": cutoff,
            "flagged_agents": sum(bool(r["flags"]) for r in results),
            "actions": [action for r in results for action in r["actions"]],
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
                    "suggested_action": _stale_action(agent, reasons),
                })
        return {"days": days, "agents": results}

    def blast_radius(self) -> dict[str, Any]:
        agents = []
        for record in self.list_agents():
            if record["status"] not in ("pending", "active"):
                continue
            item = blast(record)
            item["factors"] = _blast_factors(record, item)
            agents.append(item)
        agents.sort(key=lambda a: (-a["score"], a["agent_id"]))
        return {"weights": blast_weights(), "agents": agents}

    def export(self, format: str = "json") -> str:
        v.choice(format, "format", ("md", "json"))
        agents = self.list_agents()
        generated = self.stamp()
        summary = self.summary(agents)
        if format == "json":
            return json.dumps(
                {"summary": summary, "generated_at": generated, "agents": agents},
                ensure_ascii=False, indent=2,
            )
        return markdown(agents, generated, summary)

    def routing_misses(self, days: int = 30) -> dict[str, Any]:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        cutoff = (self.now() - timedelta(days=days)).isoformat(timespec="microseconds")
        with self.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT f.agent_id, a.name, f.request, f.outcome, f.created_at
                FROM route_feedback f JOIN agents a ON a.agent_id = f.agent_id
                WHERE f.created_at >= ? ORDER BY f.id
                """,
                (cutoff,),
            )]
        grouped: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["outcome"] != "not_mine":
                continue
            item = grouped.setdefault(row["agent_id"], {
                "agent_id": row["agent_id"], "name": row["name"], "not_mine_count": 0, "requests": [],
            })
            item["not_mine_count"] += 1
            item["requests"].append({"request": row["request"], "reported_at": row["created_at"]})
        bots = sorted(grouped.values(), key=lambda b: (-b["not_mine_count"], b["name"].casefold()))
        for bot in bots:
            bot["hint"] = (
                f"{bot['name']} was routed {bot['not_mine_count']} request(s) it said were not its own. "
                "Review its purpose, keywords, and example_requests, and add these requests to does_not_handle "
                "or to the bot that actually handles them."
            )
        outcomes = {"mine": 0, "not_mine": 0, "partial": 0}
        for row in rows:
            outcomes[row["outcome"]] += 1
        from .miss_import import confirmed_from_feedback

        return {
            "days": days,
            "since": cutoff,
            "feedback_counts": outcomes,
            "bots": bots,
            "confirmed": confirmed_from_feedback(rows),
        }

    def confirmed_routing_misses(self, days: int | None = None) -> dict[str, Any]:
        from .miss_import import confirmed_from_feedback

        params: tuple[Any, ...] = ()
        where = ""
        since = None
        window = None
        if days is not None:
            window = v.integer(days, "days", 1, v.MAX_DAYS)
            since = (self.now() - timedelta(days=window)).isoformat(timespec="microseconds")
            where = "WHERE f.created_at >= ?"
            params = (since,)
        with self.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                f"""
                SELECT f.agent_id, a.name, f.request, f.outcome, f.created_at
                FROM route_feedback f JOIN agents a ON a.agent_id = f.agent_id
                {where} ORDER BY f.id
                """,
                params,
            )]
        return {"days": window, "since": since, "confirmed": confirmed_from_feedback(rows)}

    def connector_health(self, days: int = 7) -> dict[str, Any]:
        days = v.integer(days, "days", 1, v.MAX_DAYS)
        cutoff = (self.now() - timedelta(days=days)).isoformat(timespec="microseconds")
        with self.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT u.agent_id, a.name, u.connector, u.outcome, u.error_kind, u.count
                FROM usage_outcomes u JOIN agents a ON a.agent_id = u.agent_id
                WHERE u.reported_at >= ? ORDER BY u.connector, a.name
                """,
                (cutoff,),
            )]
        connectors: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = row["connector"].casefold()
            item = connectors.setdefault(key, {
                "connector": row["connector"], "ok": 0, "errors": 0,
                "error_kinds": {}, "bots": {},
            })
            field = "errors" if row["outcome"] == "error" else "ok"
            item[field] += row["count"]
            if row["outcome"] == "error" and row["error_kind"]:
                item["error_kinds"][row["error_kind"]] = item["error_kinds"].get(row["error_kind"], 0) + row["count"]
            bot = item["bots"].setdefault(row["agent_id"], {
                "agent_id": row["agent_id"], "name": row["name"], "ok": 0, "errors": 0,
            })
            bot[field] += row["count"]
        result = []
        for item in sorted(connectors.values(), key=lambda c: (-c["errors"], c["connector"].casefold())):
            bots = sorted(item["bots"].values(), key=lambda b: b["name"].casefold())
            affected = [b for b in bots if b["errors"]]
            total = item["ok"] + item["errors"]
            status = "healthy"
            if item["errors"] and item["errors"] / total > 0.5:
                status = "failing"
            elif item["errors"]:
                status = "degraded"
            result.append({
                "connector": item["connector"],
                "ok": item["ok"],
                "errors": item["errors"],
                "status": status,
                "error_kinds": dict(sorted(item["error_kinds"].items())),
                "affected_bots": affected,
                "bots": bots,
            })
        return {
            "days": days,
            "since": cutoff,
            "note": "Only usage reported with an outcome is counted. Reports without outcome are not classified.",
            "connectors": result,
        }

    def digest(self, since: int = 7) -> dict[str, Any]:
        """Compact admin health summary for a scheduled relay."""
        since = v.integer(since, "since", 1, v.MAX_DAYS)
        now = self.now()
        cutoff_dt = now - timedelta(days=since)
        cutoff = cutoff_dt.isoformat(timespec="microseconds")
        stale_window = stale_days()
        newly_stale = []
        for agent in self.stale_agents(stale_window)["agents"]:
            reasons = []
            heartbeat = datetime.fromisoformat(agent["last_heartbeat"])
            if "stale_heartbeat" in agent["reasons"]:
                became_stale = heartbeat + timedelta(days=stale_window)
                if became_stale >= cutoff_dt:
                    reasons.append("stale_heartbeat")
            if "review_overdue" in agent["reasons"]:
                review = datetime.fromisoformat(agent["review_by"]).date()
                if review >= cutoff_dt.date():
                    reasons.append("review_overdue")
            if reasons:
                newly_stale.append({
                    "agent_id": agent["agent_id"],
                    "name": agent["name"],
                    "status": agent["status"],
                    "last_heartbeat": agent["last_heartbeat"],
                    "review_by": agent["review_by"],
                    "reasons": reasons,
                    "suggested_action": agent["suggested_action"],
                })

        connectors_in_error = [
            {
                "connector": item["connector"],
                "status": item["status"],
                "ok": item["ok"],
                "errors": item["errors"],
                "error_kinds": item["error_kinds"],
                "affected_bots": [
                    {"agent_id": bot["agent_id"], "name": bot["name"]}
                    for bot in item["affected_bots"]
                ],
            }
            for item in self.connector_health(since)["connectors"]
            if item["errors"]
        ]

        miss_bots = self.routing_misses(since)["bots"]
        routing_misses = [
            {
                "agent_id": bot["agent_id"],
                "name": bot["name"],
                "not_mine_count": bot["not_mine_count"],
                "sample_requests": [row["request"] for row in bot["requests"][:3]],
                "hint": bot["hint"],
            }
            for bot in miss_bots[:5]
        ]

        pending_approvals = [
            {
                "agent_id": agent["agent_id"],
                "name": agent["name"],
                "section": agent["section"],
                "registered_at": agent["registered_at"],
            }
            for agent in self.list_agents(status="pending")
        ]
        pending_changes = [
            {
                "change_id": item["id"],
                "agent_id": item["agent_id"],
                "created_at": item["created_at"],
            }
            for item in self.list_pending_changes("pending")
        ]
        pending_claims = [
            {
                "claim_id": item["id"],
                "agent_id": item["agent_id"],
                "kind": item["kind"],
                "verification_code": item["verification_code"],
                "created_at": item["created_at"],
            }
            for item in self.list_claims("pending")
        ]
        with self.transaction() as conn:
            missing_tokens = [
                dict(row) for row in conn.execute(
                    """
                    SELECT agent_id, name, owner, section
                    FROM agents
                    WHERE status = 'active'
                      AND (bot_token_hash IS NULL OR bot_token_hash = '')
                    ORDER BY section, name, agent_id
                    """
                )
            ]

        counts = {
            "newly_stale_agents": len(newly_stale),
            "connectors_in_error": len(connectors_in_error),
            "routing_miss_bots": len(miss_bots),
            "pending_approvals": len(pending_approvals),
            "pending_changes": len(pending_changes),
            "pending_claims": len(pending_claims),
            "active_without_token": len(missing_tokens),
        }
        return {
            "generated_at": self.stamp(),
            "since_days": since,
            "since": cutoff,
            "stale_days": stale_window,
            "counts": counts,
            "newly_stale_agents": newly_stale[:20],
            "connectors_in_error": connectors_in_error[:20],
            "routing_misses": routing_misses,
            "pending_approvals": pending_approvals[:20],
            "pending_changes": pending_changes[:20],
            "pending_claims": pending_claims[:20],
            "active_without_token": missing_tokens[:20],
            "summary": digest_summary(since, counts),
        }


def digest_summary(since: int, counts: dict[str, int]) -> str:
    parts = [
        (counts["newly_stale_agents"], "newly stale bot", "newly stale bots"),
        (counts["connectors_in_error"], "connector in error", "connectors in error"),
        (counts["routing_miss_bots"], "routing-miss bot", "routing-miss bots"),
        (counts["pending_approvals"], "pending approval", "pending approvals"),
        (counts["pending_changes"], "pending change", "pending changes"),
        (counts["pending_claims"], "pending claim", "pending claims"),
        (counts["active_without_token"], "active bot without a token", "active bots without a token"),
    ]
    items = [
        f"{count} {singular if count == 1 else plural}"
        for count, singular, plural in parts
        if count
    ]
    prefix = f"Rollcall digest for the last {since} day{'s' if since != 1 else ''}"
    if not items:
        return f"{prefix}: nothing needs attention."
    return f"{prefix}: " + ", ".join(items) + "."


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


def _stale_action(agent: dict[str, Any], reasons: list[str]) -> str:
    name = agent["name"]
    if agent["status"] == "pending":
        return f"Approve or reject {name}; it is still waiting for owner approval."
    if "stale_heartbeat" in reasons and "review_overdue" in reasons:
        return f"Ask {name} to check in; if it is no longer used, retire it. Its review date has also passed, so review its access."
    if "stale_heartbeat" in reasons:
        return f"Ask {name} to send a heartbeat; if it is no longer used, retire it."
    return f"Review {name}'s access and purpose, then set a new review_by date."


def _blast_factors(record: dict[str, Any], item: dict[str, Any]) -> list[dict[str, Any]]:
    breakdown = item["breakdown"]
    classes = ", ".join(sorted(record["data_classes"])) or "none"
    connectors = sorted({c.strip() for c in record["connectors"]})
    return [
        {"factor": "data_classes", "points": breakdown["data"], "detail": f"Data classes: {classes}."},
        {
            "factor": "can_send_external",
            "points": breakdown["can_send_external"],
            "detail": "Can send to people outside." if record["can_send_external"] else "Does not send externally.",
        },
        {
            "factor": "can_spend",
            "points": breakdown["can_spend"],
            "detail": "Can spend money." if record["can_spend"] else "Does not spend money.",
        },
        {
            "factor": "connectors",
            "points": breakdown["connectors"],
            "detail": f"{len(connectors)} declared connector(s).",
        },
    ]


def markdown(agents: list[dict[str, Any]], generated: str, summary: dict[str, Any] | None = None) -> str:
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
    ]
    if summary is not None:
        lines += [
            "## Summary",
            "",
            f"- Total agents: {summary['total']}",
            "- By status: " + ", ".join(f"{k}: {n}" for k, n in summary["by_status"].items()),
            "- By section: " + (", ".join(f"{_cell(k)}: {n}" for k, n in summary["by_section"].items()) or "none"),
            f"- Stale (no heartbeat in {summary['stale_days']} days, not retired): {summary['stale_count']}",
            f"- Pending approvals: {summary['pending_approvals']}",
            "",
        ]
    lines += [
        "| " + " | ".join(title for _, title in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for agent in agents:
        lines.append("| " + " | ".join(_cell(agent[key]) for key, _ in columns) + " |")
    return "\n".join(lines) + "\n"

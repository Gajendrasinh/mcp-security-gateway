"""Human approval requests, stored in SQLite so they survive restarts."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY, client TEXT NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
  fingerprint TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
  decided_by TEXT
);
CREATE INDEX IF NOT EXISTS by_fingerprint ON approvals (fingerprint, status);
"""


class ApprovalError(Exception):
    pass


def fingerprint(client: str, tool: str, definition: str, arguments: dict[str, Any]) -> str:
    """Tie an approval to one client, one tool version and one exact set of arguments."""
    body = json.dumps([client, tool, definition, arguments], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(body.encode()).hexdigest()


class ApprovalStore:
    def __init__(
        self,
        path: Path,
        expires_seconds: int = 900,
        max_pending: int = 20,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path, self._ttl, self._max_pending, self._clock = (
            path,
            expires_seconds,
            max_pending,
            clock,
        )
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def request(self, client: str, tool: str, arguments: dict[str, Any], key: str) -> str:
        """Create a request, or return the pending one for the same call."""
        now = self._clock()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT id FROM approvals WHERE fingerprint=? AND status='pending' "
                    "AND expires>?",
                    (key, now),
                ).fetchone()
                if row:
                    return str(row["id"])
                denied = db.execute(
                    "SELECT 1 FROM approvals WHERE fingerprint=? AND status='denied' AND expires>?",
                    (key, now),
                ).fetchone()
                if denied:
                    raise ApprovalError("a person denied it")
                pending = db.execute(
                    "SELECT COUNT(*) FROM approvals WHERE client=? AND status='pending' "
                    "AND expires>?",
                    (client, now),
                ).fetchone()[0]
                if pending >= self._max_pending:
                    raise ApprovalError("too many approval requests are waiting")
                request_id = secrets.token_hex(6)
                db.execute(
                    "INSERT INTO approvals VALUES (?,?,?,?,?,'pending',?,?,NULL)",
                    (request_id, client, tool, json.dumps(arguments), key, now, now + self._ttl),
                )
                return request_id
            finally:
                db.execute("COMMIT")

    def consume(self, key: str) -> tuple[str, str] | None:
        """Use an approval exactly once. Returns its id and approver."""
        with self._db() as db:
            row = db.execute(
                "UPDATE approvals SET status='used' WHERE id=(SELECT id FROM approvals "
                "WHERE fingerprint=? AND status='approved' AND expires>? LIMIT 1) "
                "RETURNING id, decided_by",
                (key, self._clock()),
            ).fetchall()
        return (row[0]["id"], row[0]["decided_by"]) if row else None

    def decide(self, request_id: str, approver: str, approve: bool) -> None:
        now = self._clock()
        with self._db() as db:
            rows = db.execute(
                "UPDATE approvals SET status=?, decided_by=?, expires=? "
                "WHERE id=? AND status='pending' AND expires>? RETURNING id",
                ("approved" if approve else "denied", approver, now + self._ttl, request_id, now),
            ).fetchall()
        if not rows:
            raise ApprovalError("no pending request with this id")

    def pending(self) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, client, tool, arguments, expires FROM approvals "
                "WHERE status='pending' AND expires>? ORDER BY created",
                (self._clock(),),
            ).fetchall()
        return [{**dict(r), "arguments": json.loads(r["arguments"])} for r in rows]

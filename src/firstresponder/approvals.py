"""Persistent, single-use human approvals for validated sandbox actions (R4.3)."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, JsonValue

from firstresponder.policy import Decision, PolicyResult
from firstresponder.schemas.tool_args import ToolCall
from firstresponder.trace import TraceWriter

ApprovalStatus = Literal["pending", "approved", "denied", "expired"]


class Approval(BaseModel):
    id: str
    run_id: str
    tool: str
    args: dict[str, JsonValue]
    risk: Literal["high"]
    status: ApprovalStatus
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None


class ApprovalQueue:
    """Bind a human decision to a single persisted call (R4.3, R9.1)."""

    def __init__(self, path: Path, trace: TraceWriter, timeout_s: float = 120) -> None:
        if not 0 < timeout_s < float("inf"):
            raise ValueError("Expected a positive finite approval timeout")
        self.path = path
        self.trace = trace
        self.timeout = timedelta(seconds=timeout_s)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._write() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, tool TEXT NOT NULL,
                    args TEXT NOT NULL, risk TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT,
                    consumed_at TEXT
                )"""
            )

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def request(self, run_id: str, call: ToolCall, policy_result: PolicyResult) -> str:
        """Persist the exact prepared gateway call (R4.3)."""
        if (
            policy_result.decision != Decision.REQUIRE_APPROVAL
            or policy_result.risk != "high"
        ):
            raise ValueError("Expected an action requiring human approval")
        approval_id = uuid4().hex
        with self._write() as db:
            db.execute(
                """INSERT INTO approvals (id, run_id, tool, args, risk, status, created_at)
                   VALUES (?, ?, ?, ?, 'high', 'pending', ?)""",
                (approval_id, run_id, call.tool, json.dumps(call.args), self._now()),
            )
        return approval_id

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def _expire(self, db: sqlite3.Connection, *, startup: bool = False) -> None:
        cutoff = (datetime.now(UTC) - self.timeout).isoformat()
        rows = db.execute(
            """UPDATE approvals SET status='expired', decided_at=?, decided_by='system'
               WHERE status='pending' AND (created_at <= ? OR ?)
               RETURNING id, run_id, tool""",
            (self._now(), cutoff, startup),
        ).fetchall()
        for row in rows:
            self.trace.write(
                row["run_id"],
                "approval_expired",
                tool=row["tool"],
                approval_id=row["id"],
                status="expired",
                reason="startup" if startup else "approval_timeout",
            )

    def expire_stale(self) -> None:
        """Expire requests left by a prior process, which has no waiting runs (R4.3)."""
        with self._write() as db:
            self._expire(db, startup=True)

    def pending(self) -> list[Approval]:
        with self._write() as db:
            self._expire(db)
            rows = db.execute(
                "SELECT * FROM approvals WHERE status='pending' ORDER BY created_at"
            ).fetchall()
        return [
            Approval.model_validate({**dict(row), "args": json.loads(row["args"])})
            for row in rows
        ]

    def status(self, run_id: str, approval_id: str) -> ApprovalStatus | None:
        with self._write() as db:
            self._expire(db)
            row = db.execute(
                "SELECT status FROM approvals WHERE run_id=? AND id=?",
                (run_id, approval_id),
            ).fetchone()
        return row["status"] if row else None

    def decide(self, approval_id: str, *, approved: bool) -> bool:
        """Record an authenticated control API decision once (R4.3, R9.1)."""
        status = "approved" if approved else "denied"
        with self._write() as db:
            self._expire(db)
            row = db.execute(
                """UPDATE approvals SET status=?, decided_at=?, decided_by='control_api'
                   WHERE id=? AND status='pending' RETURNING run_id, tool""",
                (status, self._now(), approval_id),
            ).fetchone()
            if row is None:
                return False
            self.trace.write(
                row["run_id"],
                "approval_granted" if approved else "approval_denied",
                tool=row["tool"],
                approval_id=approval_id,
                status=status,
            )
        return True

    def abandon(self, run_id: str, approval_id: str) -> None:
        """Close an approval when the owning run can no longer act (R4.3)."""
        with self._write() as db:
            row = db.execute(
                """UPDATE approvals SET status='expired', decided_at=?, decided_by='system'
                   WHERE run_id=? AND id=? AND status='pending' RETURNING tool""",
                (self._now(), run_id, approval_id),
            ).fetchone()
            if row is not None:
                self.trace.write(
                    run_id,
                    "approval_expired",
                    tool=row["tool"],
                    approval_id=approval_id,
                    status="expired",
                    reason="run_stopped",
                )

    def consume(self, run_id: str, approval_id: str) -> ToolCall | None:
        """Claim the original action once, before the gateway rechecks policy (R4.3)."""
        with self._write() as db:
            row = db.execute(
                """UPDATE approvals SET consumed_at=?
                   WHERE id=? AND run_id=? AND status='approved' AND consumed_at IS NULL
                   RETURNING tool, args""",
                (self._now(), approval_id, run_id),
            ).fetchone()
            if row is None:
                return None
            return ToolCall(tool=row["tool"], args=json.loads(row["args"]))

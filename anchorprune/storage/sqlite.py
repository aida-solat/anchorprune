"""SQLite implementation of the run repository.

Uses the ``sqlite3`` standard library with JSON columns stored as TEXT, keeping
the dependency surface minimal. Audit events are inserted with ``INSERT OR
IGNORE`` keyed on their stable id, so re-persisting a rehydrated runtime never
duplicates events.

Every write runs in a transaction. ``transaction()`` groups several of them, and
takes SQLite's write lock at the start, so a version check and the writes that
depend on it cannot interleave with another thread or process.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Optional

from anchorprune.errors import StorageError
from anchorprune.storage.base import RunRepository
from anchorprune.storage.migrations import apply_schema
from anchorprune.storage.models import (
    AuditEventRecord,
    IdempotencyRecord,
    RunRecord,
    StateSnapshotRecord,
    StepMetricsRecord,
)


class SQLiteRunRepository(RunRepository):
    def __init__(self, database_path: str = ":memory:") -> None:
        self.database_path = database_path
        if database_path not in (":memory:", ""):
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False so the repository can be shared by FastAPI's
        # threadpool workers; a lock serializes access for safety.
        self._conn = sqlite3.connect(database_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        # Overwrite deleted content with zeros, so a deleted run's text does not
        # stay readable in free pages of the database file.
        self._conn.execute("PRAGMA secure_delete = ON;")
        self._lock = threading.RLock()
        self._depth = 0
        apply_schema(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- transactions -----------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            outermost = self._depth == 0
            self._depth += 1
            try:
                if outermost:
                    self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                if outermost:
                    self._conn.commit()
            except BaseException as exc:
                if outermost and self._conn.in_transaction:
                    self._conn.rollback()
                if isinstance(exc, sqlite3.Error):
                    raise StorageError(
                        f"The database write failed and was rolled back: {exc}"
                    ) from exc
                raise
            finally:
                self._depth -= 1

    def advance_version(
        self, run_id: str, *, expected: int, status: Optional[str], updated_at: str
    ) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE runs SET state_version = state_version + 1, "
                "status = COALESCE(?, status), updated_at = ? "
                "WHERE id = ? AND state_version = ?",
                (status, updated_at, run_id, expected),
            )
            return cur.rowcount == 1

    def get_idempotent(self, scope: str, key: str) -> Optional[IdempotencyRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM idempotency_keys WHERE scope = ? AND key = ?",
                (scope, key),
            ).fetchone()
        if not row:
            return None
        return IdempotencyRecord(
            scope=row["scope"],
            key=row["key"],
            run_id=row["run_id"],
            request_hash=row["request_hash"],
            response=json.loads(row["response_json"]),
            created_at=row["created_at"],
        )

    def add_idempotent(self, record: IdempotencyRecord) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO idempotency_keys (scope, key, run_id, request_hash, "
                "response_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.scope,
                    record.key,
                    record.run_id,
                    record.request_hash,
                    json.dumps(record.response),
                    record.created_at,
                ),
            )

    # ---- runs -------------------------------------------------------------

    def create_run(self, run: RunRecord) -> RunRecord:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO runs (id, goal, domain, status, config_name, "
                "metadata_json, created_at, updated_at, state_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run.id,
                    run.goal,
                    run.domain,
                    run.status,
                    run.config_name,
                    json.dumps(run.metadata),
                    run.created_at,
                    run.updated_at,
                    run.state_version,
                ),
            )
        return run

    def get_run(self, run_id: str) -> Optional[RunRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return self._row_to_run(row) if row else None

    def update_run(self, run: RunRecord) -> RunRecord:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE runs SET goal = ?, domain = ?, status = ?, config_name = ?, "
                "metadata_json = ?, updated_at = ? WHERE id = ?",
                (
                    run.goal,
                    run.domain,
                    run.status,
                    run.config_name,
                    json.dumps(run.metadata),
                    run.updated_at,
                    run.id,
                ),
            )
        return run

    def list_runs(
        self, *, limit: int = 50, offset: int = 0, domain: Optional[str] = None
    ) -> List[RunRecord]:
        query = "SELECT * FROM runs"
        params: list = []
        if domain:
            query += " WHERE domain = ?"
            params.append(domain)
        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, max(0, offset)])
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_run(row) for row in rows]

    def count_runs(self, *, domain: Optional[str] = None) -> int:
        query = "SELECT COUNT(*) FROM runs"
        params: list = []
        if domain:
            query += " WHERE domain = ?"
            params.append(domain)
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        return int(row[0]) if row else 0

    def delete_run(self, run_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            return cur.rowcount > 0

    # ---- state snapshots --------------------------------------------------

    def add_snapshot(self, snapshot: StateSnapshotRecord) -> StateSnapshotRecord:
        """Store the state, replacing an earlier snapshot of the same step.

        One snapshot per step keeps the history readable without storing the
        whole state again for each payload added between steps.
        """

        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM state_snapshots WHERE run_id = ? AND step_index = ?",
                (snapshot.run_id, snapshot.step_index),
            )
            conn.execute(
                "INSERT INTO state_snapshots (id, run_id, step_index, state_json, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    snapshot.id,
                    snapshot.run_id,
                    snapshot.step_index,
                    json.dumps(snapshot.state),
                    snapshot.created_at,
                ),
            )
        return snapshot

    def latest_snapshot(self, run_id: str) -> Optional[StateSnapshotRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM state_snapshots WHERE run_id = ? "
                "ORDER BY step_index DESC, created_at DESC, rowid DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        if not row:
            return None
        return StateSnapshotRecord(
            id=row["id"],
            run_id=row["run_id"],
            step_index=row["step_index"],
            state=json.loads(row["state_json"]),
            created_at=row["created_at"],
        )

    # ---- audit events -----------------------------------------------------

    def add_audit_events(self, events: List[AuditEventRecord]) -> None:
        if not events:
            return
        with self.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO audit_events (id, run_id, event_type, "
                "step_index, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        e.id,
                        e.run_id,
                        e.event_type,
                        e.step_index,
                        json.dumps(e.payload),
                        e.created_at,
                    )
                    for e in events
                ],
            )

    def list_audit_events(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[AuditEventRecord]:
        query = (
            "SELECT * FROM audit_events WHERE run_id = ? "
            "ORDER BY created_at ASC, rowid ASC"
        )
        params: list = [run_id]
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, max(0, offset)])
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [
            AuditEventRecord(
                id=row["id"],
                run_id=row["run_id"],
                event_type=row["event_type"],
                step_index=row["step_index"],
                payload=json.loads(row["payload_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def count_audit_events(self, run_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM audit_events WHERE run_id = ?", (run_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    # ---- step metrics -----------------------------------------------------

    def add_step_metrics(self, metrics: StepMetricsRecord) -> StepMetricsRecord:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO step_metrics (id, run_id, step_index, metrics_json, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    metrics.id,
                    metrics.run_id,
                    metrics.step_index,
                    json.dumps(metrics.metrics),
                    metrics.created_at,
                ),
            )
        return metrics

    def list_step_metrics(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[StepMetricsRecord]:
        query = "SELECT * FROM step_metrics WHERE run_id = ? ORDER BY step_index ASC"
        params: list = [run_id]
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, max(0, offset)])
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [
            StepMetricsRecord(
                id=row["id"],
                run_id=row["run_id"],
                step_index=row["step_index"],
                metrics=json.loads(row["metrics_json"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def count_step_metrics(self, run_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM step_metrics WHERE run_id = ?", (run_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    # ---- helpers ----------------------------------------------------------

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            goal=row["goal"],
            domain=row["domain"],
            status=row["status"],
            config_name=row["config_name"],
            metadata=json.loads(row["metadata_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            state_version=row["state_version"],
        )

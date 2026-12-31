"""Repository interface.

The service layer talks to storage exclusively through this interface, so an
alternative backend could be dropped in without touching services or routes. The
repository persists records only; it contains no governance or pruning logic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional

from anchorprune.storage.models import (
    AuditEventRecord,
    IdempotencyRecord,
    RunRecord,
    StateSnapshotRecord,
    StepMetricsRecord,
)


class RunRepository(ABC):
    # ---- transactions -----------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """Group writes so that they are all stored or none are.

        This default groups nothing. A backend must override it to give the
        atomicity that the SQLite repository gives.
        """

        yield self

    def advance_version(
        self, run_id: str, *, expected: int, status: Optional[str], updated_at: str
    ) -> bool:
        """Bump ``state_version`` if it still equals ``expected``.

        Returns False when the run changed or no longer exists. This default is a
        plain read and write; a backend with concurrent writers must override it.
        """

        run = self.get_run(run_id)
        if run is None or run.state_version != expected:
            return False
        run.state_version += 1
        run.updated_at = updated_at
        if status is not None:
            run.status = status
        self.update_run(run)
        return True

    def get_idempotent(self, scope: str, key: str) -> Optional[IdempotencyRecord]:
        raise NotImplementedError("This repository does not support idempotency keys.")

    def add_idempotent(self, record: IdempotencyRecord) -> None:
        raise NotImplementedError("This repository does not support idempotency keys.")

    # ---- runs -------------------------------------------------------------

    @abstractmethod
    def create_run(self, run: RunRecord) -> RunRecord: ...

    @abstractmethod
    def get_run(self, run_id: str) -> Optional[RunRecord]: ...

    @abstractmethod
    def update_run(self, run: RunRecord) -> RunRecord: ...

    @abstractmethod
    def list_runs(
        self, *, limit: int = 50, offset: int = 0, domain: Optional[str] = None
    ) -> List[RunRecord]: ...

    @abstractmethod
    def count_runs(self, *, domain: Optional[str] = None) -> int: ...

    @abstractmethod
    def delete_run(self, run_id: str) -> bool: ...

    # ---- state snapshots --------------------------------------------------

    @abstractmethod
    def add_snapshot(self, snapshot: StateSnapshotRecord) -> StateSnapshotRecord: ...

    @abstractmethod
    def latest_snapshot(self, run_id: str) -> Optional[StateSnapshotRecord]: ...

    # ---- audit events -----------------------------------------------------

    @abstractmethod
    def add_audit_events(self, events: List[AuditEventRecord]) -> None: ...

    @abstractmethod
    def list_audit_events(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[AuditEventRecord]: ...

    @abstractmethod
    def count_audit_events(self, run_id: str) -> int: ...

    # ---- step metrics -----------------------------------------------------

    @abstractmethod
    def add_step_metrics(self, metrics: StepMetricsRecord) -> StepMetricsRecord: ...

    @abstractmethod
    def list_step_metrics(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> List[StepMetricsRecord]: ...

    @abstractmethod
    def count_step_metrics(self, run_id: str) -> int: ...

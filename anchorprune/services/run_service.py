"""RunService — orchestration of the governed runtime over persistent storage.

This is the seam between HTTP and the runtime. Routes call these methods and do
nothing else; all persistence and runtime wiring lives here. Crucially, this
service contains **no** governance, pruning, or model logic — it delegates every
such decision to :class:`AnchorPruneRuntime`.

A change is computed on a runtime rebuilt from the stored snapshot, then written
in one transaction: state, audit events, metrics, and the run's version. If the
run changed in between, nothing is written and the caller gets
:class:`ConcurrencyConflictError` (HTTP 409) and can retry on the new state.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from anchorprune.blocks.models import PayloadBlockType
from anchorprune.core.audit import AuditEventType
from anchorprune.core.runtime import AnchorPruneRuntime, StepResult
from anchorprune.errors import (
    ConcurrencyConflictError,
    ContextBudgetExceededError,
    IdempotencyKeyReusedError,
    NotFoundError,
)
from anchorprune.services.runtime_service import RuntimeService
from anchorprune.storage.base import RunRepository
from anchorprune.storage.models import (
    AuditEventRecord,
    IdempotencyRecord,
    RunRecord,
    StateSnapshotRecord,
    StepMetricsRecord,
    new_id,
    now_iso,
)
from anchorprune.storage.serialization import serialize_runtime

# Idempotency keys of create requests share one scope; others use the run id.
_CREATE_SCOPE = "create_run"


def _request_hash(*parts: Any) -> str:
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _version_conflict(run_id: str, expected: int, current: int) -> ConcurrencyConflictError:
    return ConcurrencyConflictError(
        f"Run '{run_id}' changed since it was read. Nothing was written; "
        "read it again and retry.",
        details={
            "run_id": run_id,
            "expected_version": expected,
            "current_version": current,
        },
    )


class RunNotFoundError(NotFoundError):
    """Raised when a run id does not exist in storage."""

    code = "RUN_NOT_FOUND"

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"Run '{run_id}' was not found.", details={"run_id": run_id}
        )
        self.run_id = run_id


class RunService:
    def __init__(
        self,
        repository: RunRepository,
        runtime_service: Optional[RuntimeService] = None,
    ) -> None:
        self.repo = repository
        self.runtimes = runtime_service or RuntimeService()

    # ---- lifecycle --------------------------------------------------------

    def create_run(
        self,
        *,
        goal: str,
        domain: str = "default",
        config_name: str = "mock",
        system_anchors: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> RunRecord:
        request = _request_hash(
            "create_run", goal, domain, config_name, system_anchors or [], metadata or {}
        )
        stored = self._replay(_CREATE_SCOPE, idempotency_key, request)
        if stored is not None:
            return self.get_run(stored["run_id"])
        runtime = self.runtimes.build_new(domain=domain, config_name=config_name)
        runtime.create_run(goal=goal, system_anchors=system_anchors or [])

        run = RunRecord(
            id=runtime.graph.run_id,
            goal=goal,
            domain=runtime.domain_profile.name,
            status="created",
            config_name=config_name,
            metadata=metadata or {},
        )
        with self.repo.transaction():
            # Checked again under the write lock: a twin request may have won.
            stored = self._replay(_CREATE_SCOPE, idempotency_key, request)
            if stored is None:
                self.repo.create_run(run)
                self._write_state(runtime)
                self._remember(
                    _CREATE_SCOPE, idempotency_key, run.id, request, {"run_id": run.id}
                )
        return run if stored is None else self.get_run(stored["run_id"])

    def get_run(self, run_id: str) -> RunRecord:
        run = self.repo.get_run(run_id)
        if run is None:
            raise RunNotFoundError(run_id)
        return run

    def list_runs(
        self, *, limit: int = 50, offset: int = 0, domain: Optional[str] = None
    ) -> List[RunRecord]:
        return self.repo.list_runs(limit=limit, offset=offset, domain=domain)

    def count_runs(self, *, domain: Optional[str] = None) -> int:
        return self.repo.count_runs(domain=domain)

    def delete_run(self, run_id: str) -> None:
        if not self.repo.delete_run(run_id):
            raise RunNotFoundError(run_id)

    # ---- payload & steps --------------------------------------------------

    def add_payload(
        self,
        run_id: str,
        *,
        block_type: str,
        content: str,
        decision_impact: float = 0.0,
        metadata: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> str:
        request = _request_hash(
            "add_payload", block_type, content, decision_impact, metadata or {}
        )
        stored = self._replay(run_id, idempotency_key, request)
        if stored is not None:
            return stored["payload_block_id"]
        run = self._expect(run_id, expected_version)
        runtime = self._load_runtime(run_id)
        block = runtime.add_payload(
            content,
            PayloadBlockType(block_type),
            decision_impact=decision_impact,
            metadata=metadata,
        )
        with self.repo.transaction():
            self._commit_state(run, runtime, status="active")
            self._remember(
                run_id, idempotency_key, run_id, request, {"payload_block_id": block.id}
            )
        return block.id

    def run_step(
        self,
        run_id: str,
        *,
        instruction: str,
        idempotency_key: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        request = _request_hash("run_step", instruction)
        stored = self._replay(run_id, idempotency_key, request)
        if stored is not None:
            return stored
        run = self._expect(run_id, expected_version)
        runtime = self._load_runtime(run_id)
        try:
            result: StepResult = runtime.run_step(instruction)
        except ContextBudgetExceededError:
            # The step did not happen, so its state is discarded. Why it was
            # refused is still worth keeping.
            self.repo.add_audit_events(
                [
                    record
                    for record in self._audit_records(run_id, runtime)
                    if record.event_type == AuditEventType.BUDGET_EXCEEDED.value
                ]
            )
            raise
        response = {
            "run_id": run_id,
            "step_id": f"step_{result.step_index + 1:03d}",
            "step_index": result.step_index,
            "model_output": result.model_output,
            "state_summary": result.state_summary,
            "pruning_summary": result.pruning_summary,
            "metrics": {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            },
            "state_version": run.state_version + 1,
        }
        with self.repo.transaction():
            self._commit_state(run, runtime, status="active")
            self._persist_step_metrics(run_id, result)
            self._remember(run_id, idempotency_key, run_id, request, response)
        return response

    # ---- review and completion --------------------------------------------

    def review_anchor(
        self, run_id: str, anchor_id: str, *, approve: bool, reviewer: str, note: str = ""
    ) -> Dict[str, Any]:
        run = self.get_run(run_id)
        runtime = self._load_runtime(run_id)
        anchor = runtime.review_anchor(
            anchor_id, approve=approve, reviewer=reviewer, note=note
        )
        self._commit_state(run, runtime, status=None)
        return anchor.model_dump(mode="json")

    def release_block(
        self, run_id: str, block_id: str, *, reviewer: str, note: str = ""
    ) -> Dict[str, Any]:
        run = self.get_run(run_id)
        runtime = self._load_runtime(run_id)
        block = runtime.release_block(block_id, reviewer=reviewer, note=note)
        self._commit_state(run, runtime, status=None)
        return block.model_dump(mode="json")

    def complete_run(self, run_id: str) -> RunRecord:
        run = self.get_run(run_id)
        runtime = self._load_runtime(run_id)
        runtime.complete_run()
        self._commit_state(run, runtime, status="completed")
        return self.get_run(run_id)

    # ---- read models ------------------------------------------------------

    def get_state(self, run_id: str, *, include_payload: bool = True) -> Dict[str, Any]:
        snapshot = self._require_snapshot(run_id)
        graph = snapshot.state["graph"]
        anchors = list(graph.get("anchors", {}).values())
        payload_blocks = list(graph.get("payload_blocks", {}).values())
        milestones = list(graph.get("milestones", {}).values())
        state = {
            "run_id": run_id,
            "goal": graph.get("goal", ""),
            "domain": graph.get("domain", "default"),
            "step_index": graph.get("step_index", 0),
            "anchors": anchors,
            "milestones": milestones,
            "conflict_edges": graph.get("conflict_edges", []),
            "payload_blocks": payload_blocks if include_payload else [],
            "payload_block_count": len(payload_blocks),
        }
        return state

    def get_audit(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> Dict[str, Any]:
        self.get_run(run_id)  # 404 if missing
        events = self.repo.list_audit_events(run_id, limit=limit, offset=offset)
        total = self.repo.count_audit_events(run_id)
        items = [
            {
                "event_type": e.event_type,
                "step_index": e.step_index,
                "payload": e.payload,
                "created_at": e.created_at,
            }
            for e in events
        ]
        return {
            "run_id": run_id,
            "events": items,
            "limit": limit,
            "offset": offset,
            "total": total,
        }

    def get_metrics(
        self, run_id: str, *, limit: Optional[int] = None, offset: int = 0
    ) -> Dict[str, Any]:
        self.get_run(run_id)  # 404 if missing
        # Summary is computed over ALL steps so it is stable regardless of paging.
        all_steps = [r.metrics for r in self.repo.list_step_metrics(run_id)]
        total = len(all_steps)
        total_in = sum(int(s.get("input_tokens", 0)) for s in all_steps)
        total_out = sum(int(s.get("output_tokens", 0)) for s in all_steps)
        max_context = max(
            (int(s.get("input_tokens", 0)) for s in all_steps), default=0
        )
        paged = self.repo.list_step_metrics(run_id, limit=limit, offset=offset)
        return {
            "run_id": run_id,
            "steps": [r.metrics for r in paged],
            "summary": {
                "total_steps": total,
                "total_input_tokens": total_in,
                "total_output_tokens": total_out,
                "max_context_size": max_context,
            },
            "limit": limit,
            "offset": offset,
            "total": total,
        }

    # ---- internals --------------------------------------------------------

    def _load_runtime(self, run_id: str) -> AnchorPruneRuntime:
        run = self.get_run(run_id)
        snapshot = self._require_snapshot(run_id)
        return self.runtimes.rehydrate(
            domain=run.domain,
            config_name=run.config_name,
            snapshot_state=snapshot.state,
        )

    def _require_snapshot(self, run_id: str) -> StateSnapshotRecord:
        self.get_run(run_id)  # 404 if missing
        snapshot = self.repo.latest_snapshot(run_id)
        if snapshot is None:
            raise RunNotFoundError(run_id)
        return snapshot

    def _expect(self, run_id: str, expected_version: Optional[int]) -> RunRecord:
        """Read the run, refusing if the caller has seen an older version of it."""

        run = self.get_run(run_id)
        if expected_version is not None and run.state_version != expected_version:
            raise _version_conflict(run_id, expected_version, run.state_version)
        return run

    def _commit_state(
        self, run: RunRecord, runtime: AnchorPruneRuntime, *, status: Optional[str]
    ) -> None:
        """Write a change computed from ``run``, or nothing at all.

        ``run`` must have been read before the snapshot was loaded. A concurrent
        change then always shows up as a version mismatch.
        """

        with self.repo.transaction():
            if not self.repo.advance_version(
                run.id,
                expected=run.state_version,
                status=status,
                updated_at=now_iso(),
            ):
                current = self.get_run(run.id)  # 404 if deleted meanwhile
                raise _version_conflict(run.id, run.state_version, current.state_version)
            self._write_state(runtime)

    def _write_state(self, runtime: AnchorPruneRuntime) -> None:
        run_id = runtime.graph.run_id
        self.repo.add_snapshot(
            StateSnapshotRecord(
                id=new_id("snap"),
                run_id=run_id,
                step_index=runtime.graph.step_index,
                state=serialize_runtime(runtime),
            )
        )
        self.repo.add_audit_events(self._audit_records(run_id, runtime))

    def _replay(
        self, scope: str, key: Optional[str], request_hash: str
    ) -> Optional[Dict[str, Any]]:
        if key is None:
            return None
        record = self.repo.get_idempotent(scope, key)
        if record is None:
            return None
        if record.request_hash != request_hash:
            raise IdempotencyKeyReusedError(
                "This idempotency key was already used for a different request.",
                details={"idempotency_key": key},
            )
        return record.response

    def _remember(
        self,
        scope: str,
        key: Optional[str],
        run_id: str,
        request_hash: str,
        response: Dict[str, Any],
    ) -> None:
        if key is not None:
            self.repo.add_idempotent(
                IdempotencyRecord(
                    scope=scope,
                    key=key,
                    run_id=run_id,
                    request_hash=request_hash,
                    response=response,
                )
            )

    def _persist_step_metrics(self, run_id: str, result: StepResult) -> None:
        summary = result.state_summary
        self.repo.add_step_metrics(
            StepMetricsRecord(
                id=new_id("metric"),
                run_id=run_id,
                step_index=result.step_index,
                metrics={
                    "step": result.step_index + 1,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "anchors": summary.get("anchors", 0),
                    "payload_blocks": summary.get("payload_blocks", 0),
                    "quarantined": summary.get("quarantined_blocks", 0),
                },
            )
        )

    @staticmethod
    def _audit_records(
        run_id: str, runtime: AnchorPruneRuntime
    ) -> List[AuditEventRecord]:
        records: List[AuditEventRecord] = []
        for event in runtime.audit.events:
            records.append(
                AuditEventRecord(
                    id=event.id,
                    run_id=run_id,
                    event_type=event.event_type.value,
                    step_index=event.step_index,
                    payload=event.detail,
                    created_at=event.timestamp.isoformat(),
                )
            )
        return records

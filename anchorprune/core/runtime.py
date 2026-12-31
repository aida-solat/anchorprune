"""AnchorPrune Runtime.

The main agent execution loop. Each step:

    1. Extract candidate anchors from new payload, govern them.
    2. Prune the state graph (anchor-aware).
    3. Compose a governed context.
    4. Call the LLM.
    5. Ingest the model output as payload and govern any proposed anchors.
    6. Record audit events and metrics.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from anchorprune.anchors.extractor import _split_sentences
from anchorprune.anchors.extractors.base import AnchorExtractor
from anchorprune.anchors.extractors.heuristic import HeuristicAnchorExtractor
from anchorprune.anchors.governor import AnchorGovernor
from anchorprune.anchors.models import (
    Anchor,
    AnchorClass,
    AnchorDecision,
    AnchorDecisionAction,
    AnchorPriority,
    AnchorSource,
    AnchorStatus,
    AnchorType,
    CandidateAnchor,
)
from anchorprune.anchors.registry import HybridAnchorRegistry
from anchorprune.anchors.weighting import score_authority
from anchorprune.blocks.models import PayloadBlock, PayloadBlockType, PruningState
from anchorprune.blocks.parser import BlockParser, estimate_tokens
from anchorprune.conflicts.detector import ContradictionFn, detect_conflict
from anchorprune.conflicts.detectors.base import ConflictDetector
from anchorprune.conflicts.models import ConflictEdge, ConflictKind
from anchorprune.conflicts.statements import reports_opposed
from anchorprune.core.audit import AuditEventType, AuditLog
from anchorprune.core.context_composer import ComposedContext, ContextComposer
from anchorprune.core.state_graph import GovernedStateGraph
from anchorprune.core.tokens import TokenCounter
from anchorprune.domains.models import DomainProfile
from anchorprune.domains.profiles import get_domain_profile
from anchorprune.errors import (
    ContextBudgetExceededError,
    NotFoundError,
    RuntimeStateError,
    SystemAnchorIntegrityError,
)
from anchorprune.evidence.linker import EvidenceLinker
from anchorprune.evidence.models import EvidenceRef
from anchorprune.llm.base import LLMClient
from anchorprune.milestones.extractor import MilestoneExtractor
from anchorprune.milestones.models import ReasoningMilestone
from anchorprune.pruning.compressors.base import Compressor
from anchorprune.pruning.pruner import AnchorAwarePruner, PruningAction, PruningOp

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalized(text: str) -> str:
    return " ".join(text.lower().split()).strip(" -*.")


def _anchor_fingerprint(anchor: Anchor) -> str:
    return f"{anchor.content}|{anchor.priority.value}|{anchor.status.value}"


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


_TOOL_REPORTS = (PayloadBlockType.TOOL_OUTPUT, PayloadBlockType.ERROR_LOG)


def _require_reviewer(reviewer: str) -> str:
    if not reviewer or not reviewer.strip():
        raise ValueError("A reviewer identity is required.")
    return reviewer.strip()


class StepResult(BaseModel):
    run_id: str
    step_index: int
    model_output: str
    composed_prompt: str
    state_summary: Dict[str, int]
    pruning_summary: Dict[str, int]
    anchor_decisions: List[AnchorDecision] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class StepComposition:
    """Governance + composition output for one step, produced *before* the
    model is called.

    This is the seam the v0.6 integration layer needs: a caller can obtain the
    governed context, run its own model, and then hand the output back for
    ingestion. The runtime still owns every governance decision; this object
    merely carries the in-flight step state (the composed context plus the
    anchor decisions and pruning actions already applied) across that boundary.
    """

    composed: ComposedContext
    decisions: List[AnchorDecision] = field(default_factory=list)
    actions: List[PruningAction] = field(default_factory=list)


class AnchorPruneRuntime:
    def __init__(
        self,
        llm: LLMClient,
        domain_profile: Optional[DomainProfile] = None,
        *,
        contradiction_fn: Optional[ContradictionFn] = None,
        anchor_extractor: Optional[AnchorExtractor] = None,
        compressor: Optional[Compressor] = None,
        conflict_detector: Optional[ConflictDetector] = None,
        token_counter: Optional[TokenCounter] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        self.llm = llm
        self.clock: Clock = clock or _utc_now
        # Optional semantic detector: adds a scoring penalty, never a gate.
        self.conflict_detector = conflict_detector
        self.domain_profile = domain_profile or get_domain_profile("default")

        self.parser = BlockParser()
        self.linker = EvidenceLinker()
        # Pluggable components default to the deterministic heuristic pipeline,
        # so the runtime and benchmark behave exactly as in v0.1/v0.2 unless a
        # model-based adapter is explicitly injected (e.g. via config.factory).
        self.extractor = anchor_extractor or HeuristicAnchorExtractor(linker=self.linker)
        self.governor = AnchorGovernor(contradiction_fn=contradiction_fn)
        self.milestone_extractor = MilestoneExtractor()
        self.pruner = AnchorAwarePruner(
            milestone_extractor=self.milestone_extractor, compressor=compressor
        )
        self.composer = ContextComposer(token_counter)

        self.graph = GovernedStateGraph(domain=self.domain_profile.name)
        self.registry = HybridAnchorRegistry()
        self.audit = AuditLog()
        # What register_system_anchor accepted, checked before every composition.
        self._system_ledger: Dict[str, str] = {}
        self._screened: Dict[str, Any] = {}

        # Optional policy pack that configured this runtime (set by
        # policy_packs.apply.build_runtime_from_pack). Configuration only.
        self.policy_pack: Any = None

        # Cumulative benchmark metrics.
        self.metrics: Dict[str, Any] = {
            "steps": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "blocks_preserved": 0,
            "blocks_compressed": 0,
            "blocks_evicted": 0,
            "blocks_quarantined": 0,
            "anchors_approved": 0,
            "candidates_rejected": 0,
            "candidates_duplicate": 0,
            "candidates_quarantined": 0,
            "anchors_pending": 0,
        }

    # ---- run lifecycle ----------------------------------------------------

    def create_run(
        self,
        goal: str,
        system_anchors: Optional[List[Dict[str, Any]]] = None,
    ) -> GovernedStateGraph:
        self.graph.goal = goal
        for spec in system_anchors or []:
            self.register_system_anchor(spec)
        self.audit.record(
            AuditEventType.RUN_CREATED,
            self.graph.step_index,
            run_id=self.graph.run_id,
            goal=goal,
            domain=self.domain_profile.name,
        )
        return self.graph

    def register_system_anchor(self, spec: Dict[str, Any]) -> Anchor:
        anchor = Anchor(
            content=spec["content"],
            anchor_class=AnchorClass.SYSTEM,
            anchor_type=AnchorType(spec.get("anchor_type", "policy")),
            priority=AnchorPriority(spec.get("priority", "critical")),
            source=AnchorSource.HUMAN,
            weight=1.0,
            status=AnchorStatus.APPROVED,
            created_at=self.clock(),
        )
        self.graph.add_anchor(anchor)
        self.registry.add(anchor)
        self._system_ledger[anchor.id] = _anchor_fingerprint(anchor)
        return anchor

    def register_domain_anchor(self, spec: Dict[str, Any]) -> Anchor:
        """Seed a pre-approved domain anchor (e.g. from a policy pack)."""

        anchor = Anchor(
            content=spec["content"],
            anchor_class=AnchorClass.DOMAIN,
            anchor_type=AnchorType(spec.get("anchor_type", "policy")),
            priority=AnchorPriority(spec.get("priority", "high")),
            source=AnchorSource.POLICY_DOCUMENT,
            weight=spec.get("weight", 0.9),
            status=AnchorStatus.APPROVED,
            expires=spec.get("expires"),
            created_at=self.clock(),
        )
        self.graph.add_anchor(anchor)
        self.registry.add(anchor)
        return anchor

    @classmethod
    def from_policy_pack(
        cls,
        *,
        llm: LLMClient,
        policy_pack: Any,
        anchor_extractor: Optional[AnchorExtractor] = None,
        compressor: Optional[Compressor] = None,
    ) -> "AnchorPruneRuntime":
        """Build a runtime configured by a policy pack (name or pack object).

        The pack supplies the domain profile and conflict patterns and seeds its
        pre-approved anchors. Governance is still performed by the Anchor
        Governor; the pack only configures it.
        """

        from anchorprune.policy_packs.apply import build_runtime_from_pack

        return build_runtime_from_pack(
            policy_pack,
            llm=llm,
            anchor_extractor=anchor_extractor,
            compressor=compressor,
        )

    def restore(
        self, graph: GovernedStateGraph, metrics: Optional[Dict[str, Any]] = None
    ) -> None:
        """Load persisted state. The host vouches for the graph it passes in."""

        self.graph = graph
        if metrics is not None:
            self.metrics = {**self.metrics, **metrics}
        self.registry = HybridAnchorRegistry.from_anchors(list(graph.anchors.values()))
        self._system_ledger = {
            a.id: _anchor_fingerprint(a)
            for a in graph.anchors_by_class(AnchorClass.SYSTEM, include_inactive=True)
        }
        self._screened = {}

    # ---- evidence & payload ----------------------------------------------

    def add_evidence(self, evidence: EvidenceRef) -> EvidenceRef:
        if "created_at" not in evidence.model_fields_set:
            evidence.created_at = self.clock()
        return self.graph.add_evidence(evidence)

    def invalidate_evidence(
        self, evidence_id: str, reason: str, *, superseded_by: Optional[str] = None
    ) -> List[str]:
        """Withdraw evidence and everything that rested only on it.

        Returns the ids of anchors that became ``INVALIDATED``. An anchor with
        other valid evidence, or one a reviewer approved, stays active. Payload
        the caller explicitly tied to the evidence is evicted; payload linked
        only by keyword overlap is marked obsolete, which lowers its utility.
        """

        evidence = self.graph.evidence_refs.get(evidence_id)
        if evidence is None:
            raise NotFoundError(
                f"Evidence '{evidence_id}' was not found.",
                details={"evidence_id": evidence_id},
            )
        evidence.invalidated = True
        evidence.invalidated_reason = reason
        evidence.superseded_by = superseded_by

        def unsupported(refs: List[str]) -> bool:
            return evidence_id in refs and not self._valid_evidence(refs)

        affected: List[str] = []
        for anchor in list(self.graph.anchors.values()):
            if (
                anchor.anchor_class != AnchorClass.SYSTEM
                and anchor.reviewed_by is None
                and anchor.status in (AnchorStatus.APPROVED, AnchorStatus.PENDING_REVIEW)
                and unsupported(anchor.evidence_refs)
            ):
                self._set_status(anchor, AnchorStatus.INVALIDATED, "EVIDENCE_INVALIDATED")
                affected.append(anchor.id)
        for milestone in self.graph.active_milestones():
            if unsupported(milestone.evidence_refs):
                self._deactivate_milestone(milestone, "EVIDENCE_INVALIDATED")
        for block in self.graph.live_blocks():
            if not block.quarantined and unsupported(block.evidence_refs):
                if block.evidence_asserted:
                    block.evicted = True
                    block.pruning_state = PruningState.EVICTED
                else:
                    block.obsolete = True
        self.audit.record(
            AuditEventType.EVIDENCE_INVALIDATED,
            self.graph.step_index,
            evidence_id=evidence_id,
            reason=reason,
            superseded_by=superseded_by,
            anchors_invalidated=affected,
        )
        return affected

    def update_evidence(self, evidence_id: str, replacement: EvidenceRef) -> List[str]:
        """Replace evidence with a newer version and invalidate the old one."""

        if evidence_id not in self.graph.evidence_refs:
            raise NotFoundError(
                f"Evidence '{evidence_id}' was not found.",
                details={"evidence_id": evidence_id},
            )
        self.add_evidence(replacement)
        return self.invalidate_evidence(
            evidence_id, "SUPERSEDED_BY_UPDATE", superseded_by=replacement.id
        )

    def add_payload(
        self,
        content: str,
        block_type: PayloadBlockType,
        *,
        evidence_refs: Optional[List[str]] = None,
        decision_impact: float = 0.0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> PayloadBlock:
        self._require_open()
        if not 0.0 <= decision_impact <= 1.0:
            raise ValueError(
                f"decision_impact must be between 0 and 1 (got {decision_impact})."
            )
        block = self.parser.parse(
            content,
            block_type,
            step_index=self.graph.step_index,
            evidence_refs=evidence_refs,
            metadata=metadata,
        )
        block.decision_impact = decision_impact
        block.evidence_asserted = bool(evidence_refs)
        return self._admit(block)

    def adopt_block(self, block: PayloadBlock) -> PayloadBlock:
        """Ingest a caller-built block as if its content had just arrived.

        Governance-owned fields are reset, so a block cannot arrive already
        compressed, linked to an anchor, or released from quarantine.
        """

        self._require_open()
        if block.id in self.graph.payload_blocks:
            raise RuntimeStateError(
                f"Payload block '{block.id}' already exists in this run.",
                details={"block_id": block.id},
            )
        fresh = block.model_copy(
            deep=True,
            update={
                "pruning_state": PruningState.ACTIVE,
                "quarantined": False,
                "compressed": False,
                "evicted": False,
                "linked_anchor_ids": [],
                "utility_score": 0.0,
                "conflict_severity": 0.0,
                "evidence_asserted": bool(block.evidence_refs),
                "quarantine_reason": None,
                "released_by": None,
                "governed_digest": None,
                "step_index": self.graph.step_index,
                "token_estimate": estimate_tokens(block.content),
            },
        )
        self._admit(fresh)
        if block.quarantined or block.pruning_state == PruningState.QUARANTINED:
            self._quarantine_block(fresh, "QUARANTINED_BY_CALLER")
        return fresh

    def _admit(self, block: PayloadBlock) -> PayloadBlock:
        if not block.evidence_refs:
            block.evidence_refs = self.linker.link(block.content, self.graph.evidence_refs)
        self.graph.add_payload_block(block)
        self.audit.record(
            AuditEventType.PAYLOAD_ADDED,
            self.graph.step_index,
            block_id=block.id,
            block_type=block.block_type.value,
        )
        return block

    def add_tool_output(
        self,
        tool_name: str,
        content: str,
        *,
        metadata: Optional[Dict[str, Any]] = None,
        decision_impact: float = 0.0,
        evidence_refs: Optional[List[str]] = None,
        block_type: PayloadBlockType = PayloadBlockType.TOOL_OUTPUT,
    ) -> PayloadBlock:
        """Ingest a tool result as a governed payload block.

        Convenience for tool-calling agents. The ``tool_name`` is recorded in
        the block metadata so downstream governance, audit, and the dashboard
        can attribute the payload to its source. The tool output is treated as
        ordinary payload: it must still pass through the Anchor Governor and the
        pruner like any other state — this helper adds no privilege.
        """

        meta = dict(metadata or {})
        meta.setdefault("tool_name", tool_name)
        return self.add_payload(
            content,
            block_type,
            evidence_refs=evidence_refs,
            decision_impact=decision_impact,
            metadata=meta,
        )

    # ---- governance -------------------------------------------------------

    def ingest_candidate(self, candidate: CandidateAnchor) -> AnchorDecision:
        self.audit.record(
            AuditEventType.ANCHOR_PROPOSED,
            self.graph.step_index,
            content=candidate.content,
            source=candidate.source.value,
        )
        # The hard gate runs first, so nothing below can pre-empt it.
        conflict = self.governor.screen(candidate.content, self.registry)
        decision = None if conflict else self._precheck(candidate)
        replaced: List[Anchor] = []
        if decision is None:
            decision = self.governor.evaluate_candidate_anchor(
                candidate,
                self.registry,
                self.domain_profile,
                evidence_index=self.graph.evidence_refs,
                age_days=self._evidence_age_days(candidate.evidence_refs),
                semantic_conflict=0.0 if conflict else self._semantic_conflict(candidate),
            )
            decision, replaced = self._resolve_conflicting_facts(candidate, decision)
        created_id = self._apply_decision(candidate, decision, conflict)
        self._replace_facts(replaced, created_id)
        if created_id or decision.reason == "LOW_ANCHOR_VALUE":
            if candidate.source == AnchorSource.TRUSTED_TOOL and not decision.requires_review:
                self._withdraw_outdated_reports(candidate)
        self.audit.record(
            AuditEventType.ANCHOR_DECISION,
            self.graph.step_index,
            content=candidate.content,
            action=decision.action.value,
            weight=round(decision.weight, 4),
            reason=decision.reason,
            target_anchor_id=decision.target_anchor_id,
            conflict_category=decision.conflict_category,
            conflict_rule=decision.conflict_rule,
            requires_review=decision.requires_review,
        )
        return decision

    def _precheck(self, candidate: CandidateAnchor) -> Optional[AnchorDecision]:
        """Decisions that follow from existing state, before any scoring."""

        def decide(action: AnchorDecisionAction, reason: str, target: Optional[str] = None):
            return AnchorDecision(
                action=action, weight=0.0, reason=reason, target_anchor_id=target
            )

        sources = [
            self.graph.payload_blocks[b]
            for b in candidate.linked_block_ids
            if b in self.graph.payload_blocks
        ]
        if sources and all(b.quarantined for b in sources):
            return decide(AnchorDecisionAction.REJECT, "SOURCE_BLOCK_QUARANTINED")
        known = [r for r in candidate.evidence_refs if r in self.graph.evidence_refs]
        if known and not self._valid_evidence(known):
            return decide(AnchorDecisionAction.REJECT, "EVIDENCE_INVALIDATED")

        key = _normalized(candidate.content)
        same = [a for a in self.graph.anchors.values() if _normalized(a.content) == key]
        for anchor in same:
            if anchor.status in (AnchorStatus.APPROVED, AnchorStatus.PENDING_REVIEW):
                return decide(
                    AnchorDecisionAction.DUPLICATE, "ALREADY_ANCHORED", anchor.id
                )
        for anchor in same:
            # A reviewer's refusal stands, and an old block cannot revive a fact
            # that something newer replaced.
            if anchor.status == AnchorStatus.REJECTED:
                return decide(
                    AnchorDecisionAction.REJECT, "REJECTED_BY_REVIEWER", anchor.id
                )
            if set(anchor.source_block_ids) & set(candidate.linked_block_ids):
                return decide(
                    AnchorDecisionAction.REJECT,
                    f"ANCHOR_ALREADY_{anchor.status.value.upper()}",
                    anchor.id,
                )
        for milestone in self.graph.active_milestones():
            if (
                milestone.stage == "governor_retained"
                and _normalized(milestone.finding) == key
                and self._valid_evidence(candidate.evidence_refs)
                == self._valid_evidence(milestone.evidence_refs)
            ):
                return decide(
                    AnchorDecisionAction.DUPLICATE, "ALREADY_A_MILESTONE", milestone.id
                )
        return None

    def _semantic_conflict(self, candidate: CandidateAnchor) -> float:
        """Severity from the optional semantic detector. Never a gate."""

        if self.conflict_detector is None:
            return 0.0
        severity = 0.0
        for edge in self.conflict_detector.detect(candidate, self.registry):
            if edge.critical:
                continue  # hard gates belong to the deterministic detector
            self.graph.add_conflict(edge)
            severity = max(severity, edge.severity)
        return severity

    def _opposing_facts(self, content: str) -> List[Tuple[Anchor, ConflictEdge]]:
        """Active non-system facts that ``content`` contradicts, domain first."""

        retained = [
            Anchor(
                id=m.id,
                content=m.finding,
                anchor_class=AnchorClass.RUNTIME,
                source=m.source,
                evidence_refs=m.evidence_refs,
                source_block_ids=m.linked_block_ids,
            )
            for m in self.graph.active_milestones()
            if m.source is not None
        ]
        found = []
        for fact in [
            *self.graph.domain_anchors(),
            *self.graph.runtime_anchors(),
            *retained,
        ]:
            edge = detect_conflict(content, fact)
            if edge is not None:
                found.append((fact, edge))
        return found

    def _resolve_conflicting_facts(
        self, candidate: CandidateAnchor, decision: AnchorDecision
    ) -> Tuple[AnchorDecision, List[Anchor]]:
        """Settle contradictions with facts already held.

        A domain anchor always wins. Otherwise the newer statement replaces the
        older one, unless its source has less authority, or equal authority but no
        evidence where the older one has some. Returns the decision and the facts to replace.
        """

        if decision.action not in (
            AnchorDecisionAction.APPROVE_DOMAIN_ANCHOR,
            AnchorDecisionAction.APPROVE_RUNTIME_ANCHOR,
            AnchorDecisionAction.RETAIN_AS_MILESTONE,
        ):
            return decision, []
        replaced: List[Anchor] = []
        for fact, edge in self._opposing_facts(candidate.content):
            edge.source_ref = (candidate.linked_block_ids or [candidate.content[:64]])[0]
            self.graph.add_conflict(edge)
            self._audit_conflict(candidate.content, edge)
            newer, older = score_authority(candidate.source), score_authority(fact.source)
            if fact.anchor_class == AnchorClass.DOMAIN:
                reason = "CONFLICTS_WITH_DOMAIN_ANCHOR"
            elif newer < older:
                reason = "CONFLICTS_WITH_HIGHER_AUTHORITY_ANCHOR"
            elif (
                newer == older
                and self._valid_evidence(fact.evidence_refs)
                and not self._valid_evidence(candidate.evidence_refs)
            ):
                reason = "CONFLICTS_WITH_BETTER_SUPPORTED_FACT"
            else:
                replaced.append(fact)
                continue
            rejected = decision.model_copy(
                update={
                    "action": AnchorDecisionAction.REJECT,
                    "reason": reason,
                    "expires": None,
                    "requires_review": False,
                    "target_anchor_id": fact.id,
                    "conflict_category": edge.category,
                    "conflict_rule": edge.reason,
                }
            )
            return rejected, []
        if decision.requires_review:
            return decision, []  # nothing is replaced until a reviewer approves
        if replaced:
            decision = decision.model_copy(update={"target_anchor_id": replaced[0].id})
        return decision, replaced

    def _replace_facts(self, replaced: List[Anchor], new_id: Optional[str]) -> None:
        for fact in replaced:
            anchor = self.graph.anchors.get(fact.id)
            if anchor is not None:
                self._set_status(anchor, AnchorStatus.SUPERSEDED, "REPLACED_BY_NEWER_FACT")
                anchor.superseded_by = new_id
            else:
                self._deactivate_milestone(
                    self.graph.milestones[fact.id], "REPLACED_BY_NEWER_FACT"
                )
            self._withdraw_text(
                fact.content, fact.source_block_ids, "REPLACED_BY_NEWER_FACT"
            )

    def _withdraw_outdated_reports(self, candidate: CandidateAnchor) -> None:
        """Let a new tool report replace an older, opposite one that is only payload.

        Most tool results score too low to become facts, so nothing else would
        ever remove "the test failed" once "the test passed" arrives. A report
        with evidence yields only to one that has evidence too.
        """

        blocks = self.graph.payload_blocks
        source = next((b for b in candidate.linked_block_ids if b in blocks), None)
        if source is None or blocks[source].block_type not in _TOOL_REPORTS:
            return
        supported = bool(self._valid_evidence(candidate.evidence_refs))
        for block in list(blocks.values()):
            if block.id == source:
                return  # only what arrived earlier can be outdated
            if (
                block.block_type not in _TOOL_REPORTS
                or block.evicted
                or block.quarantined
                or (not supported and self._valid_evidence(block.evidence_refs))
            ):
                continue
            for sentence in _split_sentences(block.content):
                if reports_opposed(candidate.content, sentence):
                    self._withdraw_text(sentence, [block.id], "REPLACED_BY_NEWER_REPORT")

    def _apply_decision(
        self,
        candidate: CandidateAnchor,
        decision: AnchorDecision,
        conflict: Optional[ConflictEdge] = None,
    ) -> Optional[str]:
        """Carry out a decision. Returns the id of the created fact, if any."""

        action = decision.action
        if action in (
            AnchorDecisionAction.APPROVE_DOMAIN_ANCHOR,
            AnchorDecisionAction.APPROVE_RUNTIME_ANCHOR,
        ):
            anchor = self.governor.decision_to_anchor(candidate, decision)
            if anchor is None:
                return None
            anchor.created_at = self.clock()
            anchor.expires = self._deadline(candidate) or anchor.expires
            self.graph.add_anchor(anchor)
            self.registry.add(anchor)
            if anchor.is_active:
                self.metrics["anchors_approved"] += 1
            else:
                self.metrics["anchors_pending"] += 1
            self._link_blocks(candidate, anchor)
            return anchor.id
        elif action == AnchorDecisionAction.DUPLICATE:
            self.metrics["candidates_duplicate"] += 1
            known = self.graph.milestones.get(decision.target_anchor_id or "")
            if known is not None:
                known.linked_block_ids += [
                    b for b in candidate.linked_block_ids if b not in known.linked_block_ids
                ]
            existing = self.graph.anchors.get(decision.target_anchor_id or "")
            # Repeating a system rule must not buy a block permanent retention.
            if existing and existing.anchor_class != AnchorClass.SYSTEM:
                self._link_blocks(candidate, existing)
        elif action == AnchorDecisionAction.QUARANTINE:
            self.registry.quarantine(candidate)
            self.metrics["candidates_quarantined"] += 1
            edge = conflict or ConflictEdge(
                source_ref=candidate.content[:64],
                target_ref=decision.target_anchor_id or "system",
                kind=ConflictKind.SYSTEM_ANCHOR,
                severity=1.0,
                critical=True,
                reason=decision.conflict_rule,
                statement=candidate.content[:200],
                category=decision.conflict_category,
            )
            blocks = [
                self.graph.payload_blocks[b]
                for b in candidate.linked_block_ids
                if b in self.graph.payload_blocks
            ]
            if blocks:
                edge.source_ref = blocks[0].id
            self.graph.add_conflict(edge)
            self._audit_conflict(candidate.content, edge)
            for block in blocks:
                self._quarantine_block(block, decision.reason or edge.reason or "conflict")
        elif action == AnchorDecisionAction.RETAIN_AS_MILESTONE:
            milestone = self.milestone_extractor.from_candidate(
                candidate, weight=decision.weight, step_index=self.graph.step_index
            )
            milestone.created_at = self.clock()
            milestone.expires = self._deadline(candidate)
            return self.graph.add_milestone(milestone).id
        else:  # REJECT
            self.metrics["candidates_rejected"] += 1
        return None

    def _deadline(self, candidate: CandidateAnchor) -> Optional[str]:
        """When a fact of this type expires, if the domain profile limits it."""

        ttl = self.domain_profile.anchor_ttl_days.get(candidate.anchor_type.value)
        return None if ttl is None else (self.clock() + timedelta(days=ttl)).isoformat()

    def _link_blocks(self, candidate: CandidateAnchor, anchor: Anchor) -> None:
        for block_id in candidate.linked_block_ids:
            block = self.graph.payload_blocks.get(block_id)
            if block is None:
                continue
            if anchor.id not in block.linked_anchor_ids:
                block.linked_anchor_ids.append(anchor.id)
            if block_id not in anchor.source_block_ids:
                anchor.source_block_ids.append(block_id)

    def _audit_conflict(self, content: str, edge: ConflictEdge) -> None:
        self.audit.record(
            AuditEventType.CONFLICT_DETECTED,
            self.graph.step_index,
            content=content[:500],
            source_ref=edge.source_ref,
            target_ref=edge.target_ref,
            critical=edge.critical,
            category=edge.category,
            statement=edge.statement,
            reason=edge.reason,
        )

    # ---- quarantine -------------------------------------------------------

    def _screen_block(self, block: PayloadBlock) -> bool:
        """Hard-gate one block's whole text. Returns True when quarantined."""

        if block.quarantined or block.released_by is not None:
            return block.quarantined
        # Screening is pure, so repeat it only when the text or the rules change.
        inputs = (block.content, tuple(sorted(self._system_ledger.values())))
        if self._screened.get(block.id) == inputs:
            return False
        edge = self.governor.screen(block.content, self.registry)
        if edge is None:
            self._screened[block.id] = inputs
            return False
        edge.source_ref = block.id
        self.graph.add_conflict(edge)
        self._audit_conflict(block.content, edge)
        self._quarantine_block(block, "CRITICAL_CONFLICT_WITH_SYSTEM_ANCHOR")
        return True

    def _quarantine_block(self, block: PayloadBlock, reason: str) -> None:
        """Isolate a block together with everything derived from it."""

        block.quarantined = True
        block.pruning_state = PruningState.QUARANTINED
        block.conflict_severity = 1.0
        block.quarantine_reason = reason

        def tainted(block_ids: List[str]) -> bool:
            sources = [self.graph.payload_blocks.get(b) for b in block_ids]
            return block.id in block_ids and all(b is None or b.quarantined for b in sources)

        for anchor in list(self.graph.anchors.values()):
            if (
                anchor.anchor_class != AnchorClass.SYSTEM
                and anchor.reviewed_by is None
                and anchor.status in (AnchorStatus.APPROVED, AnchorStatus.PENDING_REVIEW)
                and tainted(anchor.source_block_ids)
            ):
                self._set_status(
                    anchor, AnchorStatus.QUARANTINED, "SOURCE_BLOCK_QUARANTINED"
                )
        for milestone in self.graph.active_milestones():
            if tainted(milestone.linked_block_ids):
                self._deactivate_milestone(milestone, "SOURCE_BLOCK_QUARANTINED")

    def release_block(self, block_id: str, *, reviewer: str, note: str = "") -> PayloadBlock:
        """Clear a false-positive quarantine on a human reviewer's authority.

        The block becomes ordinary payload. It is not screened again and never
        yields anchors; anchors its quarantine withdrew stay withdrawn.
        """

        reviewer = _require_reviewer(reviewer)
        block = self.graph.payload_blocks.get(block_id)
        if block is None:
            raise NotFoundError(
                f"Payload block '{block_id}' was not found.", details={"block_id": block_id}
            )
        if not block.quarantined:
            raise RuntimeStateError(
                f"Payload block '{block_id}' is not quarantined.",
                details={"block_id": block_id},
            )
        block.quarantined = False
        block.pruning_state = PruningState.ACTIVE
        block.conflict_severity = 0.0
        block.released_by = reviewer
        self.audit.record(
            AuditEventType.BLOCK_RELEASED,
            self.graph.step_index,
            block_id=block_id,
            reviewer=reviewer,
            note=note,
            quarantine_reason=block.quarantine_reason,
        )
        return block

    # ---- anchor lifecycle -------------------------------------------------

    def review_anchor(
        self, anchor_id: str, *, approve: bool, reviewer: str, note: str = ""
    ) -> Anchor:
        """Record a human decision on a pending anchor.

        This is the only way out of ``PENDING_REVIEW``. No ingestion path calls
        it, so neither a model nor payload text can act as the reviewer. The host
        application is responsible for authenticating ``reviewer``.
        """

        reviewer = _require_reviewer(reviewer)
        anchor = self.graph.anchors.get(anchor_id)
        if anchor is None:
            raise NotFoundError(
                f"Anchor '{anchor_id}' was not found.", details={"anchor_id": anchor_id}
            )
        if anchor.status != AnchorStatus.PENDING_REVIEW:
            raise RuntimeStateError(
                f"Anchor '{anchor_id}' is {anchor.status.value}, not pending review.",
                details={"anchor_id": anchor_id, "status": anchor.status.value},
            )
        if approve:
            conflict = self.governor.screen(anchor.content, self.registry)
            if conflict is not None:
                raise RuntimeStateError(
                    f"Anchor '{anchor_id}' conflicts with a system anchor and cannot "
                    "be approved.",
                    details={"anchor_id": anchor_id, "conflicts_with": conflict.target_ref},
                )
        anchor.reviewed_by = reviewer
        anchor.review_note = note or None
        self._set_status(
            anchor,
            AnchorStatus.APPROVED if approve else AnchorStatus.REJECTED,
            "APPROVED_BY_REVIEWER" if approve else "REJECTED_BY_REVIEWER",
        )
        if approve:
            self.metrics["anchors_approved"] += 1
            self._replace_facts(self._weaker_facts(anchor), anchor.id)
        self.audit.record(
            AuditEventType.ANCHOR_REVIEWED,
            self.graph.step_index,
            anchor_id=anchor_id,
            approved=approve,
            reviewer=reviewer,
            note=note,
        )
        return anchor

    def _weaker_facts(self, anchor: Anchor) -> List[Anchor]:
        """Learned facts that a domain anchor set by a person contradicts."""

        return [
            fact
            for fact, _ in self._opposing_facts(anchor.content)
            if fact.anchor_class != AnchorClass.DOMAIN
        ]

    def _set_status(self, anchor: Anchor, status: AnchorStatus, reason: str) -> None:
        previous = anchor.status
        anchor.status = status
        anchor.status_reason = reason
        self.audit.record(
            AuditEventType.ANCHOR_STATUS_CHANGED,
            self.graph.step_index,
            anchor_id=anchor.id,
            previous=previous.value,
            status=status.value,
            reason=reason,
        )

    def _withdraw_text(self, text: str, block_ids: List[str], reason: str) -> None:
        """Stop showing a fact that expired or was replaced.

        The anchor or milestone is only one copy. Its source blocks and milestones still hold
        the sentence, and would keep putting it in the prompt.
        """

        key = _normalized(text)
        for block_id in block_ids:
            block = self.graph.payload_blocks.get(block_id)
            if block is None or block.evicted or block.quarantined:
                continue
            stale = [s for s in _split_sentences(block.content) if _normalized(s) == key]
            if not stale:
                block.obsolete = True  # reworded since; lower its utility instead
                continue
            content = block.content
            for sentence in stale:
                content = content.replace(sentence, "", 1)
            block.content = content.strip()
            block.token_estimate = estimate_tokens(block.content)
            if not block.content:
                block.content = text  # keep the evicted text inspectable
                block.evicted = True
                block.pruning_state = PruningState.EVICTED
            self.audit.record(
                AuditEventType.PAYLOAD_WITHDRAWN,
                self.graph.step_index,
                block_id=block.id,
                text=text,
                evicted=block.evicted,
                reason=reason,
            )
        sources = set(block_ids)
        for milestone in self.graph.active_milestones():
            if sources & set(milestone.linked_block_ids) and key in _normalized(
                milestone.finding
            ):
                self._deactivate_milestone(milestone, "FACT_WITHDRAWN")

    def _deactivate_milestone(self, milestone: ReasoningMilestone, reason: str) -> None:
        milestone.active = False
        milestone.inactive_reason = reason
        self.audit.record(
            AuditEventType.MILESTONE_DEACTIVATED,
            self.graph.step_index,
            milestone_id=milestone.id,
            reason=reason,
        )

    def _expire_anchors(self) -> None:
        now = self.clock()
        for anchor in list(self.graph.anchors.values()):
            if (
                anchor.anchor_class == AnchorClass.SYSTEM
                or anchor.status not in (AnchorStatus.APPROVED, AnchorStatus.PENDING_REVIEW)
                or anchor.expires in (None, "end_of_run")
            ):
                continue
            # Keeping a fact whose lifetime is unreadable would be a guess.
            deadline = _parse_time(anchor.expires)
            if deadline is None or now >= deadline:
                reason = "EXPIRED" if deadline else "UNREADABLE_EXPIRY"
                self._set_status(anchor, AnchorStatus.EXPIRED, reason)
                self._withdraw_text(anchor.content, anchor.source_block_ids, reason)
        for milestone in self.graph.active_milestones():
            deadline = _parse_time(milestone.expires)
            if deadline is not None and now >= deadline:
                self._deactivate_milestone(milestone, "EXPIRED")
                self._withdraw_text(milestone.finding, milestone.linked_block_ids, "EXPIRED")

    def _check_system_anchors(self) -> None:
        current = {
            a.id: _anchor_fingerprint(a)
            for a in self.graph.anchors_by_class(AnchorClass.SYSTEM, include_inactive=True)
        }
        if current != self._system_ledger:
            changed = sorted(
                k
                for k in current.keys() | self._system_ledger.keys()
                if current.get(k) != self._system_ledger.get(k)
            )
            raise SystemAnchorIntegrityError(
                "System anchors changed outside register_system_anchor.",
                details={"anchor_ids": changed},
            )

    def complete_run(self) -> None:
        """End the run: temporary anchors expire and no further steps are accepted."""

        self._require_open()
        for anchor in list(self.graph.anchors.values()):
            if anchor.is_active and anchor.expires == "end_of_run":
                self._set_status(anchor, AnchorStatus.EXPIRED, "END_OF_RUN")
        self.graph.completed_at = self.clock()
        self.audit.record(AuditEventType.RUN_COMPLETED, self.graph.step_index)

    def _require_open(self) -> None:
        if self.graph.completed_at is not None:
            raise RuntimeStateError(
                "The run is completed.", details={"run_id": self.graph.run_id}
            )

    def _valid_evidence(self, refs: List[str]) -> List[str]:
        index = self.graph.evidence_refs
        return [r for r in refs if r in index and not index[r].invalidated]

    def _evidence_age_days(self, refs: List[str]) -> Optional[float]:
        """Age of the freshest dated evidence, in whole days.

        Whole days keep scores stable within a run and across reruns.
        """

        ages = []
        for ref in self._valid_evidence(refs):
            evidence = self.graph.evidence_refs[ref]
            if evidence.freshness_days is not None:
                elapsed = (self.clock() - evidence.created_at).days
                ages.append(evidence.freshness_days + max(0, elapsed))
        return min(ages) if ages else None

    def _extraction_digest(self, block: PayloadBlock) -> str:
        """Fingerprint of everything that could change a block's candidates."""

        parts = [block.content, *sorted(self._system_ledger.values())]
        parts += sorted(
            f"{e.id}:{e.invalidated}:{e.reliability}"
            for e in self.graph.evidence_refs.values()
        )
        return hashlib.sha256("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()

    # ---- step -------------------------------------------------------------

    def run_step(
        self, instruction: str, output_schema: Optional[str] = None
    ) -> StepResult:
        """Run one full governed step against the runtime's own LLM.

        This is the single-call path used by the CLI, scenarios, and benchmark.
        It is now a thin composition of the two governance phases —
        :meth:`govern_and_compose` then :meth:`ingest_model_output` — with the
        runtime's LLM called in between. The behaviour is identical to v0.5;
        the phases are factored out so the v0.6 integration layer can drive the
        same governance around an *external* model call.
        """

        step = self.govern_and_compose(instruction, output_schema)
        result = self.llm.complete(step.composed.prompt)
        return self.ingest_model_output(
            result.text,
            proposed_anchor_texts=result.proposed_anchor_texts,
            composition=step,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )

    def govern_and_compose(
        self, instruction: str, output_schema: Optional[str] = None
    ) -> StepComposition:
        """Phase 1 of a step: govern current state and compose the context.

        Extracts and governs candidate anchors from active payload, runs
        anchor-aware pruning, and composes the governed context — everything
        that happens *before* the model is called. Returns a
        :class:`StepComposition` carrying the composed context plus the
        decisions and pruning actions already applied, to be handed to
        :meth:`ingest_model_output` after the model responds.
        """

        # 0. Check what must hold before anything else is decided.
        self._require_open()
        self._check_system_anchors()
        self._expire_anchors()

        # 1a. Screen every live block as a whole. Quarantining first means no
        # sentence of an unsafe block can become an anchor or a milestone.
        for block in self.graph.live_blocks():
            self._screen_block(block)

        # 1b. Extract & govern candidates from active payload whose inputs changed.
        active_blocks = []
        for block in self.graph.payload_blocks.values():
            if block.pruning_state != PruningState.ACTIVE or block.released_by:
                continue
            digest = self._extraction_digest(block)
            if block.governed_digest != digest:
                block.governed_digest = digest
                active_blocks.append(block)
        candidates = self.extractor.extract_candidates(
            active_blocks, self.graph, self.domain_profile
        )
        decisions = [self.ingest_candidate(c) for c in candidates]

        # 2. Anchor-aware pruning.
        def guard(text: str) -> Optional[str]:
            edge = self.governor.screen(text, self.registry)
            return edge.reason if edge else None

        actions = self.pruner.prune(
            self.graph, self.domain_profile, content_guard=guard
        )
        self._record_pruning(actions)

        # 3. Compose governed context.
        try:
            composed = self.composer.compose(
                self.graph,
                self.domain_profile,
                instruction,
                output_schema,
                content_guard=guard,
            )
        except ContextBudgetExceededError as exc:
            self.audit.record(
                AuditEventType.BUDGET_EXCEEDED, self.graph.step_index, **exc.details
            )
            raise
        self.audit.record(
            AuditEventType.CONTEXT_COMPOSED,
            self.graph.step_index,
            token_estimate=composed.token_estimate,
            included_blocks=len(composed.included_block_ids),
            dropped_blocks=len(composed.dropped_block_ids),
            token_budget=composed.token_budget,
            output_reserve=composed.output_reserve,
            mandatory_tokens=composed.mandatory_tokens,
            token_accuracy=composed.token_accuracy,
            compressed_blocks=composed.compressed_block_ids,
            dropped=[d.model_dump() for d in composed.dropped],
        )
        return StepComposition(composed=composed, decisions=decisions, actions=actions)

    def ingest_model_output(
        self,
        model_output: str,
        *,
        composition: StepComposition,
        proposed_anchor_texts: Optional[List[str]] = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> StepResult:
        """Phase 2 of a step: ingest the model output and finalize.

        Records token usage, ingests the model output as a governed payload
        block, governs any proposed anchors, finalizes step metrics/audit, and
        advances the step index. The model output is ordinary payload: it still
        passes through the Anchor Governor — this method grants no privilege.
        """

        # 4. Account for tokens spent on this step.
        self.metrics["total_input_tokens"] += input_tokens
        self.metrics["total_output_tokens"] += output_tokens

        # 5. Ingest model output as payload and govern proposed anchors.
        output_block = self.add_payload(model_output, PayloadBlockType.MODEL_OUTPUT)
        self._screen_block(output_block)
        for text in proposed_anchor_texts or []:
            self.ingest_candidate(
                CandidateAnchor(
                    content=text,
                    anchor_type=AnchorType.FACT,
                    source=AnchorSource.MODEL_SINGLE,
                    task_relevance=0.6,
                    volatility=0.5,
                    linked_block_ids=[output_block.id],
                )
            )

        # 6. Finalize step.
        pruning_summary = self._pruning_summary(composition.actions)
        self.metrics["steps"] += 1
        self.audit.record(
            AuditEventType.STEP_COMPLETED,
            self.graph.step_index,
            pruning_summary=pruning_summary,
        )

        step_result = StepResult(
            run_id=self.graph.run_id,
            step_index=self.graph.step_index,
            model_output=model_output,
            composed_prompt=composition.composed.prompt,
            state_summary=self.graph.summary(),
            pruning_summary=pruning_summary,
            anchor_decisions=composition.decisions,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        self.graph.step_index += 1
        return step_result

    # ---- helpers ----------------------------------------------------------

    def _record_pruning(self, actions: List[PruningAction]) -> None:
        for action in actions:
            self.audit.record(
                AuditEventType.PRUNING_ACTION,
                self.graph.step_index,
                block_id=action.block_id,
                op=action.op.value,
                utility=round(action.utility_score, 4),
                reason=action.reason,
            )
        self.metrics["blocks_preserved"] += sum(
            1 for a in actions if a.op == PruningOp.PRESERVE
        )
        self.metrics["blocks_compressed"] += sum(
            1 for a in actions if a.op == PruningOp.COMPRESS
        )
        self.metrics["blocks_evicted"] += sum(
            1 for a in actions if a.op == PruningOp.EVICT
        )
        self.metrics["blocks_quarantined"] += sum(
            1 for a in actions if a.op == PruningOp.QUARANTINE
        )

    @staticmethod
    def _pruning_summary(actions: List[PruningAction]) -> Dict[str, int]:
        return {
            "preserved": sum(1 for a in actions if a.op == PruningOp.PRESERVE),
            "compressed": sum(1 for a in actions if a.op == PruningOp.COMPRESS),
            "evicted": sum(1 for a in actions if a.op == PruningOp.EVICT),
            "quarantined": sum(1 for a in actions if a.op == PruningOp.QUARANTINE),
        }

    def benchmark_metrics(self) -> Dict[str, Any]:
        summary = self.graph.summary()
        return {
            **self.metrics,
            "final_state_size": summary["payload_blocks"]
            + summary["anchors"]
            + summary["milestones"],
            "state_summary": summary,
        }

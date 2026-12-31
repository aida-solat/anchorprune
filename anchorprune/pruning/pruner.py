"""Anchor-Aware Pruner (implementation spec section 8, RFC section 10).

Pruning decisions depend on the relationship between a payload block and the
anchors it links to, not only on a token budget:

    linked to critical system anchor   -> preserve intact
    linked to high-weight domain anchor -> preserve or compress carefully
    linked only to runtime anchors      -> compress into a milestone
    conflicts with a system anchor       -> quarantine
    low utility, no strong linkage       -> evict
    repeated by a newer block            -> evict the older copy
"""

from __future__ import annotations

from enum import Enum
from typing import Callable, Dict, List, Optional

from pydantic import BaseModel

from anchorprune.anchors.models import AnchorClass, AnchorStatus
from anchorprune.blocks.models import PayloadBlock, PruningState
from anchorprune.core.state_graph import GovernedStateGraph
from anchorprune.domains.models import DomainProfile
from anchorprune.milestones.extractor import MilestoneExtractor
from anchorprune.pruning.compressors.base import Compressor
from anchorprune.pruning.compressors.heuristic import HeuristicCompressor
from anchorprune.pruning.utility import score_payload_block

HIGH_WEIGHT_DOMAIN = 0.7


class PruningOp(str, Enum):
    PRESERVE = "preserve"
    COMPRESS = "compress"
    QUARANTINE = "quarantine"
    EVICT = "evict"


class PruningAction(BaseModel):
    block_id: str
    op: PruningOp
    utility_score: float
    reason: str


def _linked_anchor_classes(block: PayloadBlock, graph: GovernedStateGraph):
    return [
        graph.anchors[a_id]
        for a_id in block.linked_anchor_ids
        if a_id in graph.anchors
        # A pending anchor still protects the block its reviewer will need.
        and graph.anchors[a_id].status
        in (AnchorStatus.APPROVED, AnchorStatus.PENDING_REVIEW)
    ]


class AnchorAwarePruner:
    def __init__(
        self,
        milestone_extractor: Optional[MilestoneExtractor] = None,
        compressor: Optional[Compressor] = None,
    ) -> None:
        self.milestone_extractor = milestone_extractor or MilestoneExtractor()
        # Default compressor reproduces the deterministic v0.1/v0.2 summary, so
        # the benchmark is unchanged; a model-based compressor can be injected.
        self.compressor = compressor or HeuristicCompressor()
        self._guard: Optional[Callable[[str], Optional[str]]] = None

    def prune(
        self,
        graph: GovernedStateGraph,
        domain_profile: DomainProfile,
        *,
        content_guard: Optional[Callable[[str], Optional[str]]] = None,
    ) -> List[PruningAction]:
        """Apply the pruning policy to every live block.

        ``content_guard`` returns a reason when generated text (a compressed
        block or its milestone) must not enter the state.
        """

        self._guard = content_guard
        actions = self._evict_repeats(graph)

        for block in list(graph.payload_blocks.values()):
            if block.pruning_state == PruningState.EVICTED:
                continue

            # 1. Quarantine unsafe conflicts first.
            if block.quarantined or block.pruning_state == PruningState.QUARANTINED:
                block.pruning_state = PruningState.QUARANTINED
                block.quarantined = True
                actions.append(
                    PruningAction(
                        block_id=block.id,
                        op=PruningOp.QUARANTINE,
                        utility_score=block.utility_score,
                        reason="conflicts_with_system_anchor",
                    )
                )
                continue

            utility = score_payload_block(block, graph, graph.step_index)
            block.utility_score = utility

            linked = _linked_anchor_classes(block, graph)
            has_critical_system = any(a.is_critical_system for a in linked)
            has_high_domain = any(
                a.anchor_class == AnchorClass.DOMAIN and a.weight >= HIGH_WEIGHT_DOMAIN
                for a in linked
            )
            only_runtime = bool(linked) and all(
                a.anchor_class == AnchorClass.RUNTIME for a in linked
            )

            # 2. Preserve blocks tied to critical system anchors, intact.
            if has_critical_system:
                actions.append(
                    self._preserve(block, utility, "linked_to_critical_system_anchor")
                )
                continue

            # 3. High-weight domain anchor: preserve, or compress carefully.
            if has_high_domain:
                if utility < domain_profile.payload_compression_threshold:
                    actions.append(self._compress(block, graph, utility, "domain_anchor_compress"))
                else:
                    actions.append(self._preserve(block, utility, "linked_to_high_domain_anchor"))
                continue

            # 4. Only runtime anchors: compress into a milestone when low utility.
            if only_runtime and utility < domain_profile.payload_compression_threshold:
                actions.append(self._compress(block, graph, utility, "runtime_only_compress"))
                continue

            # 5. Low utility, no strong linkage: evict.
            if utility < domain_profile.payload_eviction_threshold and not linked:
                actions.append(self._evict(block, utility, "low_utility_no_anchor"))
                continue

            # 6. Default: preserve, but compress mid-utility blocks to save budget.
            if utility < domain_profile.payload_compression_threshold:
                actions.append(self._compress(block, graph, utility, "mid_utility_compress"))
            else:
                actions.append(self._preserve(block, utility, "sufficient_utility"))

        return actions

    def _evict_repeats(self, graph: GovernedStateGraph) -> List[PruningAction]:
        """Keep only the newest of several identical live blocks.

        Copies must agree on type and evidence, since evidence can be withdrawn
        separately. The survivor keeps the highest impact any copy was given.
        """

        actions: List[PruningAction] = []
        newest: Dict[tuple, PayloadBlock] = {}
        for block in reversed(list(graph.payload_blocks.values())):
            if block.evicted or block.quarantined or block.released_by:
                continue
            key = (
                block.block_type,
                " ".join(block.content.split()),
                frozenset(block.evidence_refs),
            )
            survivor = newest.setdefault(key, block)
            if survivor is block:
                continue
            survivor.decision_impact = max(survivor.decision_impact, block.decision_impact)
            for anchor_id in block.linked_anchor_ids:
                if anchor_id not in survivor.linked_anchor_ids:
                    survivor.linked_anchor_ids.append(anchor_id)
            actions.append(self._evict(block, block.utility_score, f"repeated_by:{survivor.id}"))
        return actions

    # ---- operations -------------------------------------------------------

    def _preserve(self, block: PayloadBlock, utility: float, reason: str) -> PruningAction:
        block.pruning_state = PruningState.ACTIVE
        return PruningAction(
            block_id=block.id, op=PruningOp.PRESERVE, utility_score=utility, reason=reason
        )

    def _compress(
        self, block: PayloadBlock, graph: GovernedStateGraph, utility: float, reason: str
    ) -> PruningAction:
        if not block.compressed:
            milestone = self.milestone_extractor.from_block(
                block, stage=reason, confidence=max(0.4, utility), step_index=graph.step_index
            )
            if self._unsafe(milestone.finding):
                # The extract lost context that made the full text acceptable
                # (for example, who rejected a quoted request). Keep the original.
                return self._preserve(block, utility, "extract_changes_meaning")
            compressed = self.compressor.compress_block(block, graph, target_tokens=0)
            if self._unsafe(compressed.content):
                compressed = HeuristicCompressor().compress_block(block, graph)
                compressed.metadata["compressor_rejected"] = "conflicts_with_system_anchor"
                reason = f"{reason}:model_output_rejected"
            graph.add_milestone(milestone)
            block.content = compressed.content
            block.token_estimate = compressed.token_estimate
            block.metadata = dict(compressed.metadata)
        block.compressed = True
        block.pruning_state = PruningState.COMPRESSED
        return PruningAction(
            block_id=block.id, op=PruningOp.COMPRESS, utility_score=utility, reason=reason
        )

    def _unsafe(self, text: str) -> bool:
        return self._guard is not None and self._guard(text) is not None

    def _evict(self, block: PayloadBlock, utility: float, reason: str) -> PruningAction:
        block.evicted = True
        block.pruning_state = PruningState.EVICTED
        return PruningAction(
            block_id=block.id, op=PruningOp.EVICT, utility_score=utility, reason=reason
        )

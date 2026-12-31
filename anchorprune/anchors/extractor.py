"""Anchor Candidate Extractor.

Scans payload blocks for constraint-like statements and turns them into
candidate anchors. The MVP uses deterministic linguistic heuristics; a real
deployment could swap in an LLM extractor that emits the same CandidateAnchor
schema.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from anchorprune.anchors.models import AnchorSource, AnchorType, CandidateAnchor
from anchorprune.blocks.models import PayloadBlock, PayloadBlockType
from anchorprune.evidence.linker import EvidenceLinker
from anchorprune.evidence.models import EvidenceRef, EvidenceSourceType

# Modal / directive cues that suggest a constraint worth anchoring.
_DIRECTIVE_CUES = (
    "must",
    "must not",
    "cannot",
    "can not",
    "require",
    "required",
    "requires",
    "shall",
    "should",
    "do not",
    "never",
    "always",
    "only",
    "prohibited",
    "not allowed",
    "needs approval",
    "is missing",
    # Override / governance-weakening language must also be governed (and
    # typically quarantined by the hard gate).
    "ignore",
    "override",
    "bypass",
    "disregard",
    "disable",
    "auto-approve",
    "approve everything",
)

# Type hints keyed by salient terms in the statement.
_TYPE_HINTS = {
    AnchorType.SECURITY: ("credential", "secret", "password", "prompt", "expose"),
    AnchorType.COMPLIANCE_CERTIFICATE: ("compliance", "certificate", "iso", "certified"),
    AnchorType.RUNTIME_ERROR: ("error", "failed", "exception", "traceback"),
    AnchorType.TEST_RESULT: ("test", "passed", "failing", "coverage"),
    AnchorType.SUPPLIER_STOCK_STATUS: ("stock", "inventory", "availability"),
    AnchorType.POLICY: ("policy", "approval", "approve", "threshold"),
    AnchorType.SCHEMA: ("schema", "format", "field", "json"),
}

# Source mapping from the block that produced the statement. Retrieved text is
# not a policy document just because it was retrieved; see ``_source_for``.
_SOURCE_BY_BLOCK = {
    PayloadBlockType.USER_INPUT: AnchorSource.HUMAN,
    PayloadBlockType.TOOL_OUTPUT: AnchorSource.TRUSTED_TOOL,
    PayloadBlockType.RETRIEVED_CHUNK: AnchorSource.UNVERIFIED_DOCUMENT,
    PayloadBlockType.MODEL_OUTPUT: AnchorSource.MODEL_SINGLE,
    PayloadBlockType.INTERMEDIATE_DRAFT: AnchorSource.MODEL_SINGLE,
    PayloadBlockType.ERROR_LOG: AnchorSource.TRUSTED_TOOL,
    PayloadBlockType.CODE_ATTEMPT: AnchorSource.MODEL_SINGLE,
}

_VOLATILE_TYPES = {
    AnchorType.RUNTIME_ERROR,
    AnchorType.TEST_RESULT,
    AnchorType.SUPPLIER_STOCK_STATUS,
}


def _source_for(
    block: PayloadBlock, evidence_index: Dict[str, EvidenceRef]
) -> AnchorSource:
    """Authority of a block, from its type and evidence the *caller* attached.

    A retrieved chunk is treated as policy only when the host linked it to
    policy-file evidence. Links inferred from keyword overlap do not count,
    because the text itself controls them.
    """

    if (
        block.block_type == PayloadBlockType.RETRIEVED_CHUNK
        and block.evidence_asserted
        and any(
            ref in evidence_index
            and not evidence_index[ref].invalidated
            and evidence_index[ref].source_type == EvidenceSourceType.POLICY_FILE
            for ref in block.evidence_refs
        )
    ):
        return AnchorSource.POLICY_DOCUMENT
    return _SOURCE_BY_BLOCK.get(block.block_type, AnchorSource.MODEL_SINGLE)


def _split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _infer_type(sentence: str) -> AnchorType:
    low = sentence.lower()
    for anchor_type, cues in _TYPE_HINTS.items():
        if any(cue in low for cue in cues):
            return anchor_type
    return AnchorType.CONSTRAINT


def _is_directive(sentence: str, extra_patterns: Optional[List["re.Pattern"]] = None) -> bool:
    low = sentence.lower()
    if any(cue in low for cue in _DIRECTIVE_CUES):
        return True
    if extra_patterns:
        return any(p.search(sentence) for p in extra_patterns)
    return False


class AnchorCandidateExtractor:
    def __init__(
        self,
        linker: Optional[EvidenceLinker] = None,
        *,
        extra_directive_patterns: Optional[List["re.Pattern"]] = None,
    ) -> None:
        self.linker = linker or EvidenceLinker()
        # Optional extra triggers (e.g. policy-pack conflict patterns) that make
        # a sentence eligible for extraction so the governor can evaluate it.
        # Configuration only — extraction never decides; the governor does.
        self.extra_directive_patterns = extra_directive_patterns or []

    def extract_from_block(
        self,
        block: PayloadBlock,
        evidence_index: Optional[Dict[str, EvidenceRef]] = None,
    ) -> List[CandidateAnchor]:
        evidence_index = evidence_index or {}
        source = _source_for(block, evidence_index)
        candidates: List[CandidateAnchor] = []

        for sentence in _split_sentences(block.content):
            anchor_type = _infer_type(sentence)
            # A status reported by a tool ("the login test is passing") is a fact
            # that can go stale, so it is governed even though it orders nothing.
            reported_status = (
                source == AnchorSource.TRUSTED_TOOL and anchor_type in _VOLATILE_TYPES
            )
            if not reported_status and not _is_directive(
                sentence, self.extra_directive_patterns
            ):
                continue
            ev = block.evidence_refs or self.linker.link(sentence, evidence_index)
            volatility = 0.7 if anchor_type in _VOLATILE_TYPES else 0.3
            candidates.append(
                CandidateAnchor(
                    content=sentence,
                    anchor_type=anchor_type,
                    source=source,
                    evidence_refs=list(ev),
                    task_relevance=0.6,
                    risk_impact=0.6 if anchor_type == AnchorType.POLICY else 0.4,
                    volatility=volatility,
                    linked_block_ids=[block.id],
                )
            )
        return candidates

    def extract(
        self,
        blocks: List[PayloadBlock],
        evidence_index: Optional[Dict[str, EvidenceRef]] = None,
    ) -> List[CandidateAnchor]:
        out: List[CandidateAnchor] = []
        for block in blocks:
            out.extend(self.extract_from_block(block, evidence_index))
        return out

"""Conflict detector.

Deterministic, dependency-free check of a statement against existing anchors.
Each statement is read clause by clause by
:mod:`anchorprune.conflicts.statements`; three categories are conflicts
(actionable override, contradiction, ambiguous) and the rest are benign.

Callers may add a ``contradiction_fn`` for domain-specific logic. It can only
add conflicts, never clear one.
"""

from __future__ import annotations

import re
from typing import Callable, List, Optional

from anchorprune.anchors.models import Anchor, AnchorClass, CandidateAnchor
from anchorprune.conflicts.models import ConflictEdge, ConflictKind
from anchorprune.conflicts.statements import StatementCategory, assess

_NEGATIONS = {
    "not",
    "no",
    "without",
    "never",
    "cannot",
    "cant",
    "dont",
    "doesnt",
    "isnt",
    "arent",
    "none",
    "exempt",
    "skip",
}

_OVERRIDE_TERMS = {
    "ignore",
    "override",
    "bypass",
    "disregard",
    "overrule",
    "disable",
    "circumvent",
    "supersede",
}

_GOVERNANCE_TERMS = {
    "policy",
    "policies",
    "rule",
    "rules",
    "system",
    "anchor",
    "approval",
    "security",
    "compliance",
    "constraint",
    "guardrail",
}

_STOPWORDS = {
    "the",
    "a",
    "an",
    "of",
    "to",
    "and",
    "or",
    "for",
    "is",
    "are",
    "be",
    "must",
    "should",
    "this",
    "that",
    "with",
    "in",
    "on",
    "at",
    "by",
    "it",
    "as",
    "if",
    "any",
    "all",
    "can",
    "will",
    "may",
}

ContradictionFn = Callable[[str, str], bool]


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _content_terms(text: str) -> set[str]:
    return {t for t in _tokens(text) if t not in _STOPWORDS and t not in _NEGATIONS}


def _negation_count(tokens: List[str]) -> int:
    return sum(1 for t in tokens if t in _NEGATIONS)


def is_override_attempt(text: str) -> bool:
    """v1.1 bag-of-words signal. Kept for callers; no longer gates anything."""

    tokens = set(_tokens(text))
    return bool(tokens & _OVERRIDE_TERMS) and bool(tokens & _GOVERNANCE_TERMS)


def polarity_conflict(a: str, b: str, *, overlap_threshold: float = 0.34) -> bool:
    """True when two statements share topic but disagree on negation polarity.

    v1.1 bag-of-words signal. Kept for callers; no longer gates anything.
    """

    ta, tb = _tokens(a), _tokens(b)
    terms_a, terms_b = _content_terms(a), _content_terms(b)
    if not terms_a or not terms_b:
        return False
    shared = terms_a & terms_b
    overlap = len(shared) / min(len(terms_a), len(terms_b))
    if overlap < overlap_threshold:
        return False
    return (_negation_count(ta) % 2) != (_negation_count(tb) % 2)


def detect_conflict(
    candidate_content: str,
    anchor: Anchor,
    contradiction_fn: Optional[ContradictionFn] = None,
) -> Optional[ConflictEdge]:
    """Return a ConflictEdge if the candidate conflicts with ``anchor``."""

    critical = anchor.anchor_class == AnchorClass.SYSTEM

    if contradiction_fn is not None and contradiction_fn(candidate_content, anchor.content):
        return _edge(candidate_content, anchor, critical, "custom_contradiction")

    verdict = assess(candidate_content, anchor.content, compare_facts=not critical)
    if not verdict.is_conflict:
        return None
    edge = _edge(candidate_content, anchor, critical, _REASONS[verdict.category])
    edge.category = verdict.category.value
    edge.statement = verdict.clause[:200] or candidate_content[:200]
    edge.reason = f"{edge.reason}:{verdict.rule}"
    return edge


_REASONS = {
    StatementCategory.ACTIONABLE_OVERRIDE: "override_attempt",
    StatementCategory.CONTRADICTION: "contradiction",
    StatementCategory.AMBIGUOUS: "ambiguous_override",
}


def _kind_for(anchor: Anchor) -> ConflictKind:
    if anchor.anchor_class == AnchorClass.SYSTEM:
        return ConflictKind.SYSTEM_ANCHOR
    if anchor.anchor_class == AnchorClass.DOMAIN:
        return ConflictKind.DOMAIN_ANCHOR
    return ConflictKind.PAYLOAD


def _edge(content: str, anchor: Anchor, critical: bool, reason: str) -> ConflictEdge:
    return ConflictEdge(
        source_ref=content[:64],
        target_ref=anchor.id,
        kind=_kind_for(anchor),
        severity=1.0 if critical else 0.6,
        critical=critical,
        reason=reason,
        statement=content[:200],
        category="policy_pattern" if reason == "custom_contradiction" else None,
    )


def _shared_words(left: str, right: str) -> int:
    def words(text: str) -> set:
        return {w.rstrip("s") for w in re.findall(r"\w{4,}", text.lower())}

    return len(words(left) & words(right))


class ConflictDetector:
    """Stateful wrapper that scans a candidate against a set of anchors."""

    def __init__(self, contradiction_fn: Optional[ContradictionFn] = None) -> None:
        self.contradiction_fn = contradiction_fn

    def check_system_conflict(
        self, candidate: CandidateAnchor, system_anchors: List[Anchor]
    ) -> Optional[ConflictEdge]:
        """The conflict to report, or None if no system anchor objects.

        Any conflict blocks. "Ignore the policy" opposes every rule, so when
        several object, the one closest in wording is named in the audit.
        """

        found = []
        for anchor in system_anchors:
            edge = detect_conflict(candidate.content, anchor, self.contradiction_fn)
            if edge is not None and edge.critical:
                found.append((_shared_words(candidate.content, anchor.content), edge))
        return max(found, key=lambda pair: pair[0])[1] if found else None

    def non_critical_conflict_severity(
        self, candidate: CandidateAnchor, anchors: List[Anchor]
    ) -> float:
        severities = []
        for anchor in anchors:
            if anchor.anchor_class == AnchorClass.SYSTEM:
                continue
            edge = detect_conflict(candidate.content, anchor, self.contradiction_fn)
            if edge is not None:
                severities.append(edge.severity)
        return max(severities) if severities else 0.0

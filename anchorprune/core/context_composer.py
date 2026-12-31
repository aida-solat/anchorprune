"""Context Composer.

Builds the final prompt for the LLM from the governed state graph, in order:

    1. System anchors          mandatory
    2. Domain anchors          mandatory
    3. Runtime anchors         optional, filled first
    4. Reasoning milestones    optional, filled second
    5. Payload blocks          optional, filled last; text already shown is skipped
    6. Goal and current step   mandatory
    7. Output schema           mandatory

Mandatory content is never dropped. If it does not fit the budget the composer
raises :class:`ContextBudgetExceededError`. The budget is checked against the
fully rendered prompt, headers and separators included.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from pydantic import BaseModel, Field

from anchorprune.anchors.models import Anchor
from anchorprune.blocks.models import PayloadBlock, PruningState
from anchorprune.core.state_graph import GovernedStateGraph
from anchorprune.core.tokens import HeuristicTokenCounter, TokenCounter
from anchorprune.domains.models import DomainProfile
from anchorprune.errors import ContextBudgetExceededError
from anchorprune.milestones.models import ReasoningMilestone
from anchorprune.pruning.compression import compress_text

# Returns a reason when a text must not be shown to the model, else None.
ContentGuard = Callable[[str], Optional[str]]


class DroppedItem(BaseModel):
    """An optional item left out of one composed context."""

    kind: str  # runtime_anchor | milestone | payload
    id: str
    reason: str  # token_budget | already_shown
    tokens: int


class ComposedContext(BaseModel):
    prompt: str
    token_estimate: int
    included_block_ids: List[str]
    dropped_block_ids: List[str]
    sections: List[str]

    token_budget: int = 0
    output_reserve: int = 0
    mandatory_tokens: int = 0
    token_counter: str = "heuristic"
    token_accuracy: str = "heuristic"
    compressed_block_ids: List[str] = Field(default_factory=list)
    dropped: List[DroppedItem] = Field(default_factory=list)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _indent(text: str) -> str:
    """Keep every line of untrusted text inside its own list item.

    Without this a payload containing ``\\n# System Anchors`` would render as a
    real section and could pass itself off as a governed constraint.
    """

    return "\n    ".join(text.splitlines())


def _by_weight(anchors: List[Anchor]) -> List[Anchor]:
    return sorted(anchors, key=lambda a: a.weight, reverse=True)


def _format_anchor(anchor: Anchor) -> str:
    return f"- [{anchor.priority.value}] {_one_line(anchor.content)}"


def _format_milestone(ms: ReasoningMilestone) -> str:
    return f"- ({ms.stage}, conf={ms.confidence:.2f}) {_one_line(ms.finding)}"


def _format_block(block: PayloadBlock, content: Optional[str] = None) -> str:
    text = block.content if content is None else content
    return f"- [{block.block_type.value} u={block.utility_score:.2f}] {_indent(text)}"


@dataclass
class _Optional:
    kind: str
    id: str
    line: str
    text: str  # the bare statement, to spot repeats across sections
    short_line: Optional[str] = None  # extractive version, tried before dropping


_HEADERS = {
    "system_anchors": "# System Anchors (non-negotiable)",
    "domain_anchors": "# Domain Anchors",
    "runtime_anchor": "# Runtime Anchors",
    "milestone": "# Reasoning Milestones",
    "payload": "# Relevant Payload",
}
_SECTION_NAMES = {
    "runtime_anchor": "runtime_anchors",
    "milestone": "milestones",
    "payload": "payload",
}
_MAX_FIT_ROUNDS = 6


class ContextComposer:
    def __init__(self, counter: Optional[TokenCounter] = None) -> None:
        self.counter = counter or HeuristicTokenCounter()
        # Line costs always use the offline estimator, so a networked counter is
        # called only on whole prompts.
        self._local = HeuristicTokenCounter()

    def compose(
        self,
        graph: GovernedStateGraph,
        domain_profile: DomainProfile,
        current_step_instruction: str,
        output_schema: Optional[str] = None,
        *,
        content_guard: Optional[ContentGuard] = None,
    ) -> ComposedContext:
        available = domain_profile.token_budget - domain_profile.output_reserve
        fixed = {
            "system_anchors": [_format_anchor(a) for a in graph.system_anchors()],
            "domain_anchors": [
                _format_anchor(a) for a in _by_weight(graph.domain_anchors())
            ],
        }
        goal = f"# Goal\n{graph.goal}\n\n# Current Step\n{current_step_instruction}"

        def render(lines: Dict[str, List[str]]) -> tuple[str, List[str]]:
            sections: List[str] = []
            names: List[str] = []
            for name in ("system_anchors", "domain_anchors"):
                if fixed[name]:
                    sections.append("\n".join([_HEADERS[name], *fixed[name]]))
                    names.append(name)
            for kind in ("runtime_anchor", "milestone", "payload"):
                if lines.get(kind):
                    sections.append("\n".join([_HEADERS[kind], *lines[kind]]))
                    names.append(_SECTION_NAMES[kind])
            sections.append(goal)
            names.append("goal_and_step")
            if output_schema:
                sections.append(f"# Output Schema\n{output_schema}")
                names.append("output_schema")
            return "\n\n".join(sections), names

        mandatory_prompt, _ = render({})
        mandatory = self.counter.count(mandatory_prompt)
        if mandatory > available:
            raise ContextBudgetExceededError(
                f"Mandatory context needs {mandatory} tokens but only "
                f"{max(0, available)} are available. No constraint was dropped.",
                details={
                    "token_budget": domain_profile.token_budget,
                    "output_reserve": domain_profile.output_reserve,
                    "available": available,
                    "mandatory_tokens": mandatory,
                    "token_counter": self.counter.name,
                    "token_accuracy": self.counter.accuracy,
                    "sections": {
                        "system_anchors": self._local.count("\n".join(fixed["system_anchors"])),
                        "domain_anchors": self._local.count("\n".join(fixed["domain_anchors"])),
                        "goal_and_step": self._local.count(goal),
                        "output_schema": self._local.count(output_schema or ""),
                    },
                },
            )

        items = self._optional_items(graph, content_guard)
        # Fit against the offline estimate, then verify the rendered prompt with
        # the configured counter and tighten in proportion to any overshoot.
        local_mandatory = self._local.count(mandatory_prompt)
        room = int(available * local_mandatory / max(1, mandatory)) - local_mandatory
        prompt, names, total = mandatory_prompt, render({})[1], mandatory
        chosen: Dict[str, str] = {}
        for _ in range(_MAX_FIT_ROUNDS):
            chosen = self._fit(items, room)
            lines: Dict[str, List[str]] = {}
            for item in items:
                if item.id in chosen:
                    lines.setdefault(item.kind, []).append(chosen[item.id])
            prompt, names = render(lines)
            total = self.counter.count(prompt) if chosen else mandatory
            if total <= available:
                break
            room = min(room - 1, int(room * (available - mandatory) / max(1, total - mandatory)))
        else:
            chosen = {}
            prompt, names = render({})
            total = mandatory

        payload = [i for i in items if i.kind == "payload"]
        shown = {i.text for i in items if i.id in chosen}
        return ComposedContext(
            prompt=prompt,
            token_estimate=total,
            included_block_ids=[i.id for i in payload if i.id in chosen],
            dropped_block_ids=[i.id for i in payload if i.id not in chosen],
            sections=names,
            token_budget=domain_profile.token_budget,
            output_reserve=domain_profile.output_reserve,
            mandatory_tokens=mandatory,
            token_counter=self.counter.name,
            token_accuracy=self.counter.accuracy,
            compressed_block_ids=[
                i.id for i in payload if i.id in chosen and chosen[i.id] != i.line
            ],
            dropped=[
                DroppedItem(
                    kind=i.kind,
                    id=i.id,
                    reason="already_shown" if i.text in shown else "token_budget",
                    tokens=self._local.count(i.line),
                )
                for i in items
                if i.id not in chosen
            ],
        )

    # ---- internals --------------------------------------------------------

    @staticmethod
    def _optional_items(
        graph: GovernedStateGraph, guard: Optional[ContentGuard]
    ) -> List[_Optional]:
        items = [
            _Optional("runtime_anchor", a.id, _format_anchor(a), _one_line(a.content))
            for a in _by_weight(graph.runtime_anchors())
        ]
        items += [
            _Optional("milestone", m.id, _format_milestone(m), _one_line(m.finding))
            for m in sorted(
                graph.active_milestones(), key=lambda m: m.confidence, reverse=True
            )
        ]
        blocks = [
            b
            for b in graph.payload_blocks.values()
            if b.pruning_state not in (PruningState.EVICTED, PruningState.QUARANTINED)
            and not b.quarantined
        ]
        for block in sorted(blocks, key=lambda b: b.utility_score, reverse=True):
            short = compress_text(block.content)
            # An extract can lose the sentence that made a quotation harmless.
            usable = short != block.content.strip() and not (guard and guard(short))
            items.append(
                _Optional(
                    "payload",
                    block.id,
                    _format_block(block),
                    _one_line(block.content),
                    _format_block(block, short) if usable else None,
                )
            )
        return items

    def _fit(self, items: List[_Optional], room: int) -> Dict[str, str]:
        chosen: Dict[str, str] = {}
        opened: set[str] = set()
        shown: set[str] = set()
        for item in items:
            if item.text in shown:
                continue  # a compressed block and its milestone say the same thing
            header = 0 if item.kind in opened else self._local.count(
                f"\n\n{_HEADERS[item.kind]}"
            )
            for line in (item.line, item.short_line):
                if line is None:
                    continue
                cost = header + self._local.count(f"\n{line}")
                if cost <= room:
                    chosen[item.id] = line
                    opened.add(item.kind)
                    shown.add(item.text)
                    room -= cost
                    break
        return chosen

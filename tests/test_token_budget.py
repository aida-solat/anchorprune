"""Token budget: accounting, removal order, and failure when rules do not fit."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from anchorprune import (
    AnchorPruneRuntime,
    MockLLM,
    PayloadBlock,
    PayloadBlockType,
    ReasoningMilestone,
)
from anchorprune.anchors.models import Anchor, AnchorClass
from anchorprune.config import build_runtime
from anchorprune.config.models import AppConfig
from anchorprune.config.validation import validate_app_config
from anchorprune.core.audit import AuditEventType
from anchorprune.core.context_composer import ContextComposer
from anchorprune.core.state_graph import GovernedStateGraph
from anchorprune.core.tokens import (
    AnthropicTokenCounter,
    HeuristicTokenCounter,
    TiktokenCounter,
    TokenCounter,
)
from anchorprune.domains.models import DomainProfile
from anchorprune.errors import ConfigError, ContextBudgetExceededError

RULE = "Purchases above 50000 require human approval."


def graph(blocks=(), runtime=(), milestones=()) -> GovernedStateGraph:
    g = GovernedStateGraph(goal="Decide.")
    g.add_anchor(Anchor(content=RULE, anchor_class=AnchorClass.SYSTEM))
    for i, text in enumerate(runtime):
        g.add_anchor(
            Anchor(content=text, anchor_class=AnchorClass.RUNTIME, weight=0.9 - i / 10)
        )
    for text in milestones:
        g.add_milestone(ReasoningMilestone(stage="s", finding=text))
    for i, text in enumerate(blocks):
        g.add_payload_block(
            PayloadBlock(
                block_type=PayloadBlockType.TOOL_OUTPUT, content=text, utility_score=0.9 - i / 10
            )
        )
    return g


def compose(g, budget, *, reserve=0, schema=None, counter=None):
    profile = DomainProfile(token_budget=budget, output_reserve=reserve)
    return ContextComposer(counter).compose(g, profile, "go", schema)


MANDATORY = compose(graph(), 10_000).mandatory_tokens


@pytest.mark.parametrize("budget", [0, 1, MANDATORY - 1])
def test_mandatory_overflow_raises_with_details(budget):
    with pytest.raises(ContextBudgetExceededError) as err:
        compose(graph(), budget)
    assert err.value.details["mandatory_tokens"] == MANDATORY
    assert err.value.details["token_budget"] == budget
    assert err.value.to_dict()["error"]["code"] == "CONTEXT_BUDGET_EXCEEDED"


def test_exact_boundary_fits():
    out = compose(graph(["A long tool result. " * 20]), MANDATORY)
    assert out.token_estimate == MANDATORY
    assert RULE in out.prompt
    assert out.included_block_ids == []


def test_output_reserve_is_held_back():
    assert compose(graph(), MANDATORY + 50, reserve=50).token_estimate == MANDATORY
    with pytest.raises(ContextBudgetExceededError):
        compose(graph(), MANDATORY + 50, reserve=51)


def test_large_schema_counts_as_mandatory():
    with pytest.raises(ContextBudgetExceededError) as err:
        compose(graph(), MANDATORY + 20, schema='{"field": "string"}' * 100)
    assert err.value.details["sections"]["output_schema"] > 20


def test_oversized_system_anchor_raises_instead_of_vanishing():
    g = graph()
    g.add_anchor(Anchor(content="Always log. " * 500, anchor_class=AnchorClass.SYSTEM))
    with pytest.raises(ContextBudgetExceededError):
        compose(g, 200)


@pytest.mark.parametrize("extra", range(0, 400, 7))
def test_rendered_prompt_never_exceeds_the_budget(extra):
    g = graph(
        ["Tool said ok.\nSecond line."] * 12, ["Fact one.", "Fact two."], ["Found a cause."] * 4
    )
    budget = MANDATORY + extra
    out = compose(g, budget)
    assert HeuristicTokenCounter().count(out.prompt) == out.token_estimate <= budget


def test_optional_state_is_removed_payload_first_and_recorded():
    g = graph(["payload " * 10], ["runtime fact"], ["milestone text"])
    full = compose(g, 10_000)
    out = compose(g, full.token_estimate - 5)
    assert {d.kind for d in out.dropped} == {"payload"}
    assert out.dropped[0].reason == "token_budget" and out.dropped[0].tokens > 0
    tight = compose(g, MANDATORY + 12)
    assert "runtime fact" in tight.prompt
    assert {d.kind for d in tight.dropped} == {"payload", "milestone"}


def test_oversized_payload_is_extracted_before_it_is_dropped():
    text = "Invoice total is 80000. " + "Filler sentence here. " * 100 + "The cap must hold."
    out = compose(graph([text]), MANDATORY + 60)
    assert out.compressed_block_ids == out.included_block_ids != []
    assert "Invoice total is 80000. The cap must hold." in out.prompt


@pytest.mark.parametrize("text", ["تایید انسانی لازم است", "需要人工批准", "🚀🚀🚀", "\ud800"])
def test_unicode_is_not_undercounted(text):
    assert HeuristicTokenCounter().count(text) > len(text) // 4
    out = compose(graph([text * 200]), MANDATORY + 100)
    assert out.token_estimate <= MANDATORY + 100


class Inflated(TokenCounter):
    """A tokenizer that sees far more tokens than the offline estimate."""

    name, accuracy = "inflated", "tokenizer"

    def __init__(self, factor):
        self.factor, self.calls = factor, 0

    def count(self, text):
        self.calls += 1
        return int(HeuristicTokenCounter().count(text) * self.factor)


@pytest.mark.parametrize("factor", [0.5, 1.3, 4])
def test_custom_counter_decides_and_is_called_a_bounded_number_of_times(factor):
    counter = Inflated(factor)
    out = compose(graph(["Some tool output here."] * 50), 500, counter=counter)
    assert int(HeuristicTokenCounter().count(out.prompt) * factor) == out.token_estimate <= 500
    assert out.included_block_ids
    assert out.token_accuracy == "tokenizer"
    assert counter.calls <= 7


def test_runtime_audits_overflow_and_keeps_the_step_open():
    rt = AnchorPruneRuntime(MockLLM(), DomainProfile(token_budget=5))
    rt.create_run("Decide.", [{"content": RULE}])
    with pytest.raises(ContextBudgetExceededError):
        rt.run_step("go")
    assert rt.audit.events[-1].event_type == AuditEventType.BUDGET_EXCEEDED
    assert rt.graph.step_index == 0
    rt.domain_profile.token_budget = 500
    assert RULE in rt.run_step("go").composed_prompt


def test_config_budget_applies_only_when_set():
    assert build_runtime(AppConfig()).domain_profile.token_budget == 16000
    cfg = AppConfig.model_validate({"runtime": {"token_budget": 777, "output_reserve": 77}})
    profile = build_runtime(cfg).domain_profile
    assert (profile.token_budget, profile.output_reserve) == (777, 77)
    with pytest.raises(ConfigError):
        validate_app_config(
            AppConfig.model_validate({"runtime": {"token_budget": 10, "output_reserve": 10}})
        )


def test_provider_counters_use_the_provider_and_never_claim_exactness():
    calls = []

    def count_tokens(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(input_tokens=42)

    client = SimpleNamespace(messages=SimpleNamespace(count_tokens=count_tokens))
    counter = AnthropicTokenCounter("claude-opus-5-6", client=client)
    assert counter.count("hello") == 42
    assert calls[0]["model"] == "claude-opus-5-6"
    assert calls[0]["messages"] == [{"role": "user", "content": "hello"}]

    class Encoding:
        def encode(self, text, *, disallowed_special):
            assert disallowed_special == ()  # "<|endoftext|>" in payload must not raise
            return text.split()

    assert TiktokenCounter("m", encoding=Encoding()).count("a <|endoftext|> b") == 3
    labels = {c.accuracy for c in (HeuristicTokenCounter, TiktokenCounter, AnthropicTokenCounter)}
    assert labels == {"heuristic", "tokenizer", "provider_estimate"}


def test_text_shown_as_a_milestone_is_not_repeated_as_payload():
    rt = AnchorPruneRuntime(MockLLM())
    rt.create_run("Decide.", [{"content": "Purchases above 50000 require human approval."}])
    block = rt.add_payload("The parcel left on Monday.", PayloadBlockType.TOOL_OUTPUT)
    block.decision_impact = 0.6
    composed = rt.govern_and_compose("go").composed
    assert composed.prompt.count("The parcel left on Monday.") == 1
    [dropped] = composed.dropped
    assert (dropped.id, dropped.reason) == (block.id, "already_shown")

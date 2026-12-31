"""The demo script must report what the composer did, not what pruning allowed."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

from anchorprune.core.context_composer import ContextComposer

DEMO = runpy.run_path(str(Path(__file__).parents[1] / "scripts/demo_run.py"))
MENTION, OVERRIDE = (text for _, text in DEMO["DETECTOR_STEP"])


@pytest.fixture
def run_demo(api_client, monkeypatch, capsys):
    """Run the script against a real service; return its labels and the last prompt."""

    def run(token_budget=None, strip_record=False):
        prompts = []
        compose = ContextComposer.compose

        def spy(self, graph, profile, *args, **kwargs):
            if token_budget:
                profile = profile.model_copy(update={"token_budget": token_budget})
            composed = compose(self, graph, profile, *args, **kwargs)
            prompts.append(composed.prompt)
            return composed

        def call(path, body=None):
            response = api_client.get(path) if body is None else api_client.post(path, json=body)
            assert response.status_code < 300, response.text
            data = response.json()
            if strip_record and path.endswith("/audit"):
                for event in data["events"]:
                    event["payload"].pop("dropped", None)
            return data

        monkeypatch.setattr(ContextComposer, "compose", spy)
        monkeypatch.setitem(DEMO["main"].__globals__, "call", call)
        DEMO["main"]()
        lines = capsys.readouterr().out.splitlines()
        labels = {
            text: lines[lines.index(f"    {text}") - 1].split("compressed, ")[1]
            for text in (MENTION, OVERRIDE)
        }
        return labels, prompts[-1]

    return run


def test_repeated_text_is_reported_as_carried_by_another_item(run_demo):
    labels, prompt = run_demo()
    for text in (MENTION, OVERRIDE):
        assert prompt.count(text) == 1
        assert labels[text] == "in the prompt once, through another item with the same text"
    assert "# Relevant Payload" not in prompt


def test_eligible_text_over_budget_is_not_reported_as_shown(run_demo):
    labels, prompt = run_demo(token_budget=130)
    for text in (MENTION, OVERRIDE):
        assert text not in prompt
        assert labels[text] == "eligible, but left out of the prompt (token_budget)"


def test_without_a_composer_record_only_eligibility_is_claimed(run_demo):
    labels, _ = run_demo(strip_record=True)
    assert set(labels.values()) == {"eligible for context, not necessarily shown to the model"}


@pytest.mark.parametrize(
    "state, composed, expected",
    [
        ("active", {"dropped": []}, "included in the prompt"),
        (
            "compressed",
            {"dropped": [], "compressed_blocks": ["b"]},
            "included in the prompt in shortened form",
        ),
        ("active", None, "eligible for context, not necessarily shown to the model"),
        ("quarantined", {"dropped": []}, "excluded from the prompt"),
        (
            "evicted",
            {"dropped": []},
            "block left out of the prompt; a milestone may still carry its text",
        ),
    ],
)
def test_other_outcomes(state, composed, expected):
    assert DEMO["context_fate"]({"id": "b", "pruning_state": state}, composed) == expected

"""What the provider adapters actually send and read, using fake clients."""

from types import SimpleNamespace as NS

from anchorprune.llm.anthropic_adapter import AnthropicLLM
from anchorprune.llm.base import LLMRequest
from anchorprune.llm.openai_adapter import OpenAILLM


class FakeAnthropic:
    def __init__(self, content, stop_reason="end_turn"):
        self.sent = None
        self.reply = NS(
            content=content,
            stop_reason=stop_reason,
            usage=NS(input_tokens=5, output_tokens=2),
            model="m",
        )
        self.messages = NS(create=self._create)

    def _create(self, **params):
        self.sent = params
        return self.reply


def test_anthropic_request_omits_sampling_and_empty_system():
    client = FakeAnthropic([NS(type="text", text="ok")])
    AnthropicLLM(client=client).generate(LLMRequest(prompt="hi", temperature=0.0))
    assert set(client.sent) == {"model", "max_tokens", "messages"}


def test_anthropic_temperature_is_opt_in():
    client = FakeAnthropic([NS(type="text", text="ok")])
    llm = AnthropicLLM(model="older", client=client, send_temperature=True)
    response = llm.generate(LLMRequest(prompt="hi", system="rules", temperature=0.3))
    assert client.sent["temperature"] == 0.3
    assert client.sent["system"] == "rules"
    assert response.metadata["temperature_applied"] is True


def test_anthropic_reads_only_text_blocks():
    client = FakeAnthropic(
        [NS(type="thinking", thinking="private", text="private"), NS(type="text", text="answer")]
    )
    assert AnthropicLLM(client=client).generate(LLMRequest(prompt="hi")).text == "answer"


def test_anthropic_refusal_is_visible_to_the_caller():
    client = FakeAnthropic([], stop_reason="refusal")
    response = AnthropicLLM(client=client).generate(LLMRequest(prompt="hi"))
    assert (response.text, response.metadata["stop_reason"]) == ("", "refusal")


def test_openai_uses_the_configured_output_limit():
    sent = {}

    def create(**params):
        sent.update(params)
        return NS(choices=[NS(message=NS(content="ok"))], usage=None, model="m")

    client = NS(chat=NS(completions=NS(create=create)))
    llm = OpenAILLM(client=client, max_tokens=77)
    llm.generate(LLMRequest(prompt="hi"))
    assert sent["max_tokens"] == 77
    llm.generate(LLMRequest(prompt="hi", max_tokens=5))
    assert sent["max_tokens"] == 5

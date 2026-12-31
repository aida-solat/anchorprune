"""Token counting for context budgeting.

The composer depends only on :class:`TokenCounter`. Every counter states how far
its number can be trusted through ``accuracy``:

- ``heuristic``: offline arithmetic, no tokenizer. The default.
- ``tokenizer``: a real tokenizer run on the text. Excludes chat framing.
- ``provider_estimate``: the provider's own count for a request. Anthropic
  documents its endpoint as an estimate that can differ slightly from usage.

No counter here is labelled exact, because none of them is.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from typing import Any


class TokenCounter(ABC):
    name: str = "counter"
    accuracy: str = "heuristic"

    @abstractmethod
    def count(self, text: str) -> int:
        raise NotImplementedError


class HeuristicTokenCounter(TokenCounter):
    """Deterministic, dependency-free estimate that accounts for Unicode.

    ASCII letters and spaces cost a quarter token each, digits and punctuation a
    half, and other characters half their UTF-8 length. The last rule matters:
    four characters per token undercounts Persian, Chinese, or emoji severalfold.
    """

    name = "heuristic"
    accuracy = "heuristic"

    def count(self, text: str) -> int:
        quarters = 0
        for ch in text:
            if ch.isascii():
                quarters += 1 if ch.isalpha() or ch.isspace() else 2
            else:
                quarters += 2 * len(ch.encode("utf-8", "surrogatepass"))
        return math.ceil(quarters / 4)


class TiktokenCounter(TokenCounter):
    """OpenAI tokenizer via the optional ``tiktoken`` package.

    ``tiktoken`` may download an encoding file the first time it is used. Not
    valid for Claude models, which use a different tokenizer.
    """

    accuracy = "tokenizer"

    def __init__(self, model: str = "gpt-4o-mini", *, encoding: Any = None) -> None:
        self.name = f"tiktoken:{model}"
        if encoding is None:
            try:
                import tiktoken  # type: ignore
            except ImportError as exc:
                raise ImportError(
                    "TiktokenCounter needs the 'tiktoken' package. Install it with "
                    "`pip install 'anchorprune[openai]'`."
                ) from exc
            encoding = tiktoken.encoding_for_model(model)
        self._encoding = encoding

    def count(self, text: str) -> int:
        # Payload may contain text such as "<|endoftext|>"; count it as text.
        return len(self._encoding.encode(text, disallowed_special=()))


class AnthropicTokenCounter(TokenCounter):
    """Anthropic's token counting endpoint. One network request per count."""

    accuracy = "provider_estimate"

    def __init__(self, model: str = "claude-opus-5-6", *, client: Any = None) -> None:
        self.name = f"anthropic:{model}"
        self.model = model
        if client is None:
            try:
                from anthropic import Anthropic  # type: ignore
            except ImportError as exc:
                raise ImportError(
                    "AnthropicTokenCounter needs the 'anthropic' package. Install it "
                    "with `pip install 'anchorprune[anthropic]'`."
                ) from exc
            client = Anthropic()
        self._client = client

    def count(self, text: str) -> int:
        if not text:
            return 0
        response = self._client.messages.count_tokens(
            model=self.model, messages=[{"role": "user", "content": text}]
        )
        return int(response.input_tokens)


__all__ = [
    "TokenCounter",
    "HeuristicTokenCounter",
    "TiktokenCounter",
    "AnthropicTokenCounter",
]

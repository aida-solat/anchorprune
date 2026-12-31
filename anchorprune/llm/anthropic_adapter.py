"""Anthropic LLM adapter (optional).

The ``anthropic`` package is an *optional* dependency. Importing this module is
always safe; the dependency is only required when you actually construct an
:class:`AnthropicLLM`. Install with ``pip install 'anchorprune[anthropic]'``.

This adapter performs real network calls and is therefore never used by the
deterministic benchmark pack.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from anchorprune.llm.base import LLMClient, LLMRequest, LLMResponse


class AnthropicLLM(LLMClient):
    provider = "anthropic"

    def __init__(
        self,
        model: str = "claude-opus-5-6",
        *,
        api_key: Optional[str] = None,
        max_tokens: int = 8192,
        send_temperature: bool = False,
        client: Any = None,
    ) -> None:
        self.model = model
        # Current Claude models reject sampling parameters with a 400. Enable this
        # only for an older model that still accepts them.
        self._send_temperature = send_temperature
        self._default_max_tokens = max_tokens
        if client is not None:
            self._client = client
            return
        try:
            from anthropic import Anthropic  # type: ignore
        except ImportError as exc:  # pragma: no cover - exercised via guard test
            raise ImportError(
                "The 'anthropic' package is required for AnthropicLLM. Install it "
                "with `pip install 'anchorprune[anthropic]'`."
            ) from exc
        self._client = Anthropic(api_key=api_key) if api_key else Anthropic()

    def generate(self, request: LLMRequest) -> LLMResponse:
        params: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens or self._default_max_tokens,
            "messages": [{"role": "user", "content": request.prompt}],
        }
        if request.system:
            params["system"] = request.system
        if self._send_temperature:
            params["temperature"] = request.temperature
        message = self._client.messages.create(**params)
        text = "".join(
            block.text
            for block in getattr(message, "content", [])
            if getattr(block, "type", None) == "text"
        )
        usage = getattr(message, "usage", None)
        return LLMResponse(
            text=text,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            model=getattr(message, "model", self.model),
            provider=self.provider,
            # "refusal" and "max_tokens" can both leave the text empty or partial.
            metadata={
                "stop_reason": getattr(message, "stop_reason", None),
                "temperature_applied": self._send_temperature,
            },
        )

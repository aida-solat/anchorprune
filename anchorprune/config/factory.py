"""Pipeline factory.

Builds runtime components from an :class:`AppConfig`. The constitutional rule of
v0.3 is enforced here:

    Deterministic governance remains the source of truth. Model-based adapters
    may propose, enrich, or compress state, but they never bypass the Anchor
    Governor.

When ``runtime.deterministic_benchmark_mode`` is true, every stage is forced to
its heuristic implementation regardless of other settings, so a config can never
contaminate the deterministic benchmark with a real model, randomness, or the
network.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from anchorprune.anchors.extractors.base import AnchorExtractor
from anchorprune.anchors.extractors.heuristic import HeuristicAnchorExtractor
from anchorprune.anchors.extractors.hybrid import HybridAnchorExtractor
from anchorprune.anchors.extractors.model_based import ModelBasedAnchorExtractor
from anchorprune.config.models import (
    AppConfig,
    CompressorMode,
    ConflictMode,
    EmbeddingProvider,
    ExtractorMode,
    LLMProvider,
)
from anchorprune.conflicts.detectors.base import ConflictDetector
from anchorprune.conflicts.detectors.heuristic import HeuristicConflictDetector
from anchorprune.conflicts.detectors.hybrid import HybridConflictDetector
from anchorprune.conflicts.detectors.model_based import ModelAssistedConflictDetector
from anchorprune.core.runtime import AnchorPruneRuntime
from anchorprune.core.tokens import AnthropicTokenCounter, TiktokenCounter, TokenCounter
from anchorprune.domains.profiles import get_domain_profile
from anchorprune.embeddings.base import EmbeddingClient
from anchorprune.embeddings.hash_adapter import HashEmbeddingClient
from anchorprune.evidence.linker import EvidenceLinker
from anchorprune.llm.base import LLMClient
from anchorprune.llm.local_adapter import EchoLLM
from anchorprune.llm.mock import MockLLM
from anchorprune.pruning.compressors.base import Compressor
from anchorprune.pruning.compressors.heuristic import HeuristicCompressor
from anchorprune.pruning.compressors.model_based import ModelBasedCompressor

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-6"


def _api_key(config: AppConfig) -> Optional[str]:
    """Key from the configured variable; None lets the SDK use its own lookup."""

    return os.environ.get(config.llm.api_key_env) if config.llm.api_key_env else None


@dataclass
class Pipeline:
    """Constructed runtime components for a given config."""

    config: AppConfig
    llm: LLMClient
    embeddings: EmbeddingClient
    extractor: AnchorExtractor
    conflict_detector: ConflictDetector
    compressor: Compressor


def build_llm(config: AppConfig) -> LLMClient:
    provider = config.llm.provider
    model = config.llm.model
    if provider == LLMProvider.MOCK:
        return MockLLM()
    if provider in (LLMProvider.LOCAL, LLMProvider.ECHO):
        return EchoLLM()
    if provider == LLMProvider.OPENAI:
        from anchorprune.llm.openai_adapter import OpenAILLM

        return OpenAILLM(
            model or DEFAULT_OPENAI_MODEL,
            api_key=_api_key(config),
            max_tokens=config.llm.max_tokens,
        )
    if provider == LLMProvider.ANTHROPIC:
        from anchorprune.llm.anthropic_adapter import AnthropicLLM

        chosen = model or DEFAULT_ANTHROPIC_MODEL
        if config.llm.max_tokens:
            return AnthropicLLM(
                chosen, api_key=_api_key(config), max_tokens=config.llm.max_tokens
            )
        return AnthropicLLM(chosen, api_key=_api_key(config))
    raise ValueError(f"Unsupported LLM provider: {provider}")


def build_embeddings(config: AppConfig) -> EmbeddingClient:
    if config.embeddings.provider == EmbeddingProvider.HASH:
        return HashEmbeddingClient(dim=config.embeddings.dim)
    from anchorprune.embeddings.openai_adapter import OpenAIEmbeddingClient

    return OpenAIEmbeddingClient(config.embeddings.model or "text-embedding-3-small")


def build_extractor(config: AppConfig, llm: LLMClient) -> AnchorExtractor:
    linker = EvidenceLinker()
    mode = config.extractor.mode
    if mode == ExtractorMode.HEURISTIC:
        return HeuristicAnchorExtractor(linker=linker)
    if mode == ExtractorMode.MODEL_ASSISTED:
        return ModelBasedAnchorExtractor(llm, temperature=config.llm.temperature)
    return HybridAnchorExtractor(llm, linker=linker, temperature=config.llm.temperature)


def build_conflict_detector(config: AppConfig, llm: LLMClient) -> ConflictDetector:
    mode = config.conflict_detector.mode
    if mode == ConflictMode.HEURISTIC:
        return HeuristicConflictDetector()
    if mode == ConflictMode.MODEL_ASSISTED:
        return ModelAssistedConflictDetector(llm, temperature=config.llm.temperature)
    return HybridConflictDetector(llm, temperature=config.llm.temperature)


def build_compressor(config: AppConfig, llm: LLMClient) -> Compressor:
    if config.compressor.mode == CompressorMode.HEURISTIC:
        return HeuristicCompressor()
    return ModelBasedCompressor(llm, temperature=config.llm.temperature)


def build_token_counter(config: AppConfig) -> Optional[TokenCounter]:
    """The configured counter, or None for the offline default."""

    if config.runtime.token_counter != "provider":
        return None
    if config.llm.provider == LLMProvider.ANTHROPIC:
        return AnthropicTokenCounter(config.llm.model or DEFAULT_ANTHROPIC_MODEL)
    if config.llm.provider == LLMProvider.OPENAI:
        return TiktokenCounter(config.llm.model or DEFAULT_OPENAI_MODEL)
    return None


def build_pipeline(config: AppConfig) -> Pipeline:
    # Hard safety gate: deterministic benchmark mode forces heuristic everywhere.
    if config.runtime.deterministic_benchmark_mode:
        config = config.model_copy(deep=True)
        config.extractor.mode = ExtractorMode.HEURISTIC
        config.conflict_detector.mode = ConflictMode.HEURISTIC
        config.compressor.mode = CompressorMode.HEURISTIC
        config.llm.provider = LLMProvider.MOCK

    llm = build_llm(config)
    return Pipeline(
        config=config,
        llm=llm,
        embeddings=build_embeddings(config),
        extractor=build_extractor(config, llm),
        conflict_detector=build_conflict_detector(config, llm),
        compressor=build_compressor(config, llm),
    )


def build_runtime(
    config: AppConfig, *, pipeline: Optional[Pipeline] = None
) -> AnchorPruneRuntime:
    """Construct a governed runtime wired with config-selected components.

    The Anchor Governor's hard gate stays deterministic. A model-assisted
    conflict detector, when configured, only adds non-critical penalties.
    """

    pipeline = pipeline or build_pipeline(config)
    config = pipeline.config
    conflict_detector = (
        None
        if config.conflict_detector.mode == ConflictMode.HEURISTIC
        else pipeline.conflict_detector
    )
    token_counter = build_token_counter(config)
    if config.policy_pack:
        # A policy pack configures the domain profile, conflict patterns, and
        # seed anchors. The config-selected LLM/extractor/compressor are still
        # used; the pack only supplies governance configuration.
        from anchorprune.policy_packs.apply import build_runtime_from_pack

        runtime = build_runtime_from_pack(
            config.policy_pack,
            llm=pipeline.llm,
            anchor_extractor=pipeline.extractor,
            compressor=pipeline.compressor,
            conflict_detector=conflict_detector,
            token_counter=token_counter,
        )
    else:
        runtime = AnchorPruneRuntime(
            pipeline.llm,
            domain_profile=get_domain_profile(config.domain),
            anchor_extractor=pipeline.extractor,
            compressor=pipeline.compressor,
            conflict_detector=conflict_detector,
            token_counter=token_counter,
        )
    if "token_budget" in config.runtime.model_fields_set:
        runtime.domain_profile.token_budget = config.runtime.token_budget
    if "output_reserve" in config.runtime.model_fields_set:
        runtime.domain_profile.output_reserve = config.runtime.output_reserve
    return runtime

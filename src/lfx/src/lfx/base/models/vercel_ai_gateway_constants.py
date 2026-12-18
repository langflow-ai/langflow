"""Vercel AI Gateway model catalog primitives.

Vercel AI Gateway exposes 100+ models across providers through a unified
OpenAI-compatible endpoint (``https://ai-gateway.vercel.sh/v1``) with zero
markup and automatic fallbacks.
"""

from .model_metadata import create_model_metadata

VERCEL_AI_GATEWAY_MODELS_DETAILED = [
    create_model_metadata(
        provider="Vercel AI Gateway",
        name="anthropic/claude-sonnet-4.5",
        icon="Vercel",
        tool_calling=True,
    ),
    create_model_metadata(
        provider="Vercel AI Gateway",
        name="openai/gpt-5",
        icon="Vercel",
        tool_calling=True,
    ),
    create_model_metadata(
        provider="Vercel AI Gateway",
        name="google/gemini-2.5-pro",
        icon="Vercel",
        tool_calling=True,
    ),
    create_model_metadata(
        provider="Vercel AI Gateway",
        name="deepseek/deepseek-r1",
        icon="Vercel",
        tool_calling=True,
    ),
]

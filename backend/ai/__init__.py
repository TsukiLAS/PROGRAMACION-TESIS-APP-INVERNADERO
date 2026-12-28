"""Módulo de IA local CPU-only (STT, LLM Qwen 2.5, TTS Piper)."""

from backend.ai.assistant import (
    AssistantResponse,
    EdenAssistant,
    select_qwen_model_tier,
)

__all__ = ["AssistantResponse", "EdenAssistant", "select_qwen_model_tier"]

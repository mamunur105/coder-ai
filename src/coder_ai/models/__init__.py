"""Ollama detection and read-only model inventory for CODER AI."""

from coder_ai.models.discovery import discover_models
from coder_ai.models.ollama import detect_ollama
from coder_ai.models.schema import ModelInfo, ModelInventory, OllamaStatus

__all__ = ["ModelInfo", "ModelInventory", "OllamaStatus", "detect_ollama", "discover_models"]

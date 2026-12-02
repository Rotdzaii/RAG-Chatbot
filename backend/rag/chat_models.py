from langchain_core.language_models.chat_models import BaseChatModel

from rag.ollama_models import ollama_model
from rag.openrouter_models import openrouter_chat_model


def chat_model(name: str) -> BaseChatModel:
    from config import settings

    if getattr(settings, "rag_chat_provider", "ollama") == "openrouter":
        return openrouter_chat_model(name)
    return ollama_model(name)

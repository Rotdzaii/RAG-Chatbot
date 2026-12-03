from langchain_core.language_models.chat_models import BaseChatModel

from rag.ollama_models import ollama_model
from rag.openrouter_models import openrouter_chat_model


def chat_model(name: str, *, temperature: float = 0) -> BaseChatModel:
    from config import settings

    if getattr(settings, "rag_chat_provider", "ollama") == "openrouter":
        return openrouter_chat_model(name, temperature=temperature)
    return ollama_model(name, temperature=temperature)


def generation_temperature(diverse_answers: bool) -> float:
    from config import settings

    if diverse_answers:
        return getattr(settings, "rag_diverse_generation_temperature", 0.5)
    return getattr(settings, "rag_generation_temperature", 0)

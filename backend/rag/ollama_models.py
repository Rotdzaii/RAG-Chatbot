from langchain_ollama import ChatOllama


DEFAULT_LLM_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_TIMEOUT = 120.0
DEFAULT_OLLAMA_CONTEXT = 8192
DEFAULT_OLLAMA_MAX_COSINE_DISTANCE = 0.48
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def ollama_model(name: str) -> ChatOllama:
    from config import settings

    return ChatOllama(
        model=name,
        base_url=getattr(settings, "ollama_base_url", DEFAULT_OLLAMA_URL),
        client_kwargs={
            "timeout": getattr(settings, "ollama_timeout_seconds", DEFAULT_OLLAMA_TIMEOUT),
            "trust_env": False,
            "follow_redirects": False,
        },
        reasoning=getattr(settings, "ollama_think", False),
        temperature=0,
        num_ctx=getattr(settings, "ollama_context_tokens", DEFAULT_OLLAMA_CONTEXT),
        num_predict=1024,
        disable_streaming=True,
    )

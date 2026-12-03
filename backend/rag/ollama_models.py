import httpx
from langchain_ollama import ChatOllama
from pydantic import SecretStr


DEFAULT_LLM_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_TIMEOUT = 120.0
DEFAULT_OLLAMA_CONTEXT = 8192
DEFAULT_OLLAMA_MAX_COSINE_DISTANCE = 0.48
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class _AccessServiceAuth(httpx.Auth):
    def __init__(self, client_id: SecretStr, client_secret: SecretStr) -> None:
        self._client_id = client_id
        self._client_secret = client_secret

    def auth_flow(self, request: httpx.Request):
        request.headers["CF-Access-Client-Id"] = self._client_id.get_secret_value()
        request.headers["CF-Access-Client-Secret"] = self._client_secret.get_secret_value()
        yield request


def ollama_client_kwargs(settings) -> dict:
    options = {
        "timeout": getattr(settings, "ollama_timeout_seconds", DEFAULT_OLLAMA_TIMEOUT),
        "trust_env": False,
        "follow_redirects": False,
    }
    if getattr(settings, "rag_runtime", "local") == "staging":
        options["auth"] = _AccessServiceAuth(settings.ollama_access_client_id, settings.ollama_access_client_secret)
    return options


def ollama_model(name: str, *, temperature: float = 0) -> ChatOllama:
    from config import settings

    return ChatOllama(
        model=name,
        base_url=getattr(settings, "ollama_base_url", DEFAULT_OLLAMA_URL),
        client_kwargs=ollama_client_kwargs(settings),
        reasoning=getattr(settings, "ollama_think", False),
        temperature=temperature,
        num_ctx=getattr(settings, "ollama_context_tokens", DEFAULT_OLLAMA_CONTEXT),
        num_predict=1024,
        disable_streaming=True,
    )

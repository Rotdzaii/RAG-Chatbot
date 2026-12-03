from langchain_openai import ChatOpenAI, OpenAIEmbeddings


OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_CHAT_MODEL = "openai/gpt-4.1-mini"
OPENROUTER_EMBEDDING_MODEL = "openai/text-embedding-3-small"


def openrouter_chat_model(name: str, *, temperature: float = 0) -> ChatOpenAI:
    from config import settings

    return ChatOpenAI(
        model=name,
        base_url=OPENROUTER_API_BASE,
        api_key=settings.openrouter_api_key,
        timeout=settings.openrouter_timeout_seconds,
        max_retries=0,
        temperature=temperature,
        use_responses_api=False,
        extra_body={"max_tokens": 1024, "provider": {"require_parameters": True}},
    )


def openrouter_embedding_model(dimensions: int) -> OpenAIEmbeddings:
    from config import settings

    return OpenAIEmbeddings(
        model=OPENROUTER_EMBEDDING_MODEL,
        base_url=OPENROUTER_API_BASE,
        api_key=settings.openrouter_api_key,
        dimensions=dimensions,
        request_timeout=settings.openrouter_timeout_seconds,
        max_retries=0,
        check_embedding_ctx_length=False,
    )

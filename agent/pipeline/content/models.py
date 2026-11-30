"""
The model behind the Content Agent, picked by name:

    ollama      a local model served by Ollama (testing): AGENT_LOCAL_MODEL_ID, server OLLAMA_HOST
    anthropic   Claude through the API (production): the CONTENT node's model id, key ANTHROPIC_API_KEY
    mock        a scripted model that drives the same tool loop offline (tests, demos with no model)

The run picks one with --content-provider; the admin console passes the
choice from its dropdown.
"""

from __future__ import annotations

from typing import Any, Sequence, Tuple

from pipeline.config import get_local_model_id, get_node_config

CONTENT_PROVIDERS: Sequence[str] = ("ollama", "anthropic", "mock")

# The outline plus a few sections of written copy fits easily; Ollama silently
# truncates past num_ctx, which would read like a confused model.
OLLAMA_NUM_CTX = 32_768
# One write_blocks call for an items-heavy section can run past the default 1024 tokens.
ANTHROPIC_MAX_TOKENS = 8_192


def model_id_for(provider: str) -> str:
    if provider == "ollama":
        return get_local_model_id()
    if provider == "anthropic":
        return str(get_node_config("CONTENT").model_id)
    if provider == "mock":
        return "scripted"
    raise ValueError(f"unknown content provider {provider!r} (expected {', '.join(CONTENT_PROVIDERS)})")


def content_model(provider: str) -> Tuple[Any, str]:
    """(a chat model that supports bind_tools, "<provider>:<model id>")."""
    model_id = model_id_for(provider)
    label = f"{provider}:{model_id}"
    if provider == "ollama":
        from langchain_ollama import ChatOllama  # deferred: tests never import a real model

        return ChatOllama(model=model_id, temperature=0.2, num_ctx=OLLAMA_NUM_CTX), label
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model_name=model_id, max_tokens_to_sample=ANTHROPIC_MAX_TOKENS, timeout=120.0, stop=None), label
    from .mock import MockContentModel

    return MockContentModel(), label

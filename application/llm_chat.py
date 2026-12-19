"""LiteLLM-backed chat completions (replaces direct OpenAI SDK calls in labs)."""

from __future__ import annotations

from typing import Any, List, Optional

import litellm
import requests

from application.provider_config import (
    CLOUD_CATALOGS,
    MODEL_TIMEOUT_SECONDS,
    catalog_provider,
    resolved_litellm_model,
)


def fetch_cloud_models(provider: str, api_key: str) -> List[str]:
    """Fetch the provider's catalog without sending the key to redirect targets."""
    response = requests.get(
        CLOUD_CATALOGS[provider]["models_url"],
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=MODEL_TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Invalid model list")
    return sorted({
        item["id"].strip()
        for item in payload["data"]
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
    })


def _completion(**kwargs):
    """Use the OpenAI-compatible endpoint for the configured catalog only."""
    provider = catalog_provider()
    prefix, _, model_id = kwargs["model"].partition("/")
    if provider or prefix in CLOUD_CATALOGS:
        if not provider or prefix != provider or not model_id:
            raise ValueError("Select a model for the configured provider in Lab Setup.")
        if not kwargs.get("api_key"):
            raise ValueError("Missing API key")
        kwargs["model"] = f"openai/{model_id}"
        kwargs["api_base"] = CLOUD_CATALOGS[provider]["api_base"]
    return litellm.completion(**kwargs)


def normalize_litellm_model(model: Optional[str]) -> str:
    """Bare names (e.g. gpt-3.5-turbo) become openai/ routes; None uses configured default."""
    if model is None or not str(model).strip():
        return resolved_litellm_model()
    m = str(model).strip()
    if "/" in m:
        return m
    return f"openai/{m}"


def _assistant_text(response: Any) -> str:
    if not getattr(response, "choices", None):
        return "No response content received from the model"
    msg = response.choices[0].message
    content = getattr(msg, "content", None)
    if content is None:
        return "No response content received from the model"
    return content


def chat_completion(
    messages: List[dict],
    *,
    api_key: Optional[str],
    model: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> str:
    kwargs: dict[str, Any] = {
        "model": normalize_litellm_model(model),
        "messages": messages,
        "timeout": MODEL_TIMEOUT_SECONDS,
    }
    if api_key:
        kwargs["api_key"] = api_key
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    try:
        response = _completion(**kwargs)
        return _assistant_text(response)
    except Exception as e:
        err = str(e).lower()
        if "authentication" in err or "api key" in err:
            return "Error: Invalid API key. Please provide a valid API key."
        if "rate limit" in err:
            return "Error: API rate limit exceeded. Please try again later."
        return f"Error: {str(e)}"


def completion_with_tools(
    messages: List[dict],
    *,
    api_key: str,
    tools: List[dict],
    tool_choice: str = "auto",
    model: Optional[str] = None,
) -> Any:
    kwargs: dict[str, Any] = {
        "model": normalize_litellm_model(model),
        "messages": messages,
        "tools": tools,
        "tool_choice": tool_choice,
        "timeout": MODEL_TIMEOUT_SECONDS,
        "api_key": api_key,
    }
    return _completion(**kwargs)


def completion_followup(messages: List[dict], *, api_key: str, model: Optional[str] = None) -> Any:
    kwargs: dict[str, Any] = {
        "model": normalize_litellm_model(model),
        "messages": messages,
        "timeout": MODEL_TIMEOUT_SECONDS,
        "api_key": api_key,
    }
    return _completion(**kwargs)


def format_tool_error(e: Exception) -> str:
    err = str(e).lower()
    if "authentication" in err or "api key" in err:
        return "Error: Invalid API key. Please provide a valid API key."
    if "rate limit" in err:
        return "Error: API rate limit exceeded. Please try again later."
    return f"Error: {str(e)}"

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from application import llm_chat, provider_config


@pytest.fixture(params=["openrouter", "opencode-go"])
def catalog(request, monkeypatch):
    provider = request.param
    monkeypatch.setenv("MODEL_PROVIDER", provider)
    monkeypatch.delenv("LITELLM_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-unrelated")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-other")
    monkeypatch.setattr(provider_config, "ALLOW_PRECONFIGURED_OPENAI_KEY", True)
    monkeypatch.setattr(provider_config, "PREFER_SESSION_OPENAI_KEY", True)
    env = "OPENROUTER" if provider == "openrouter" else "OPENCODE_GO"
    monkeypatch.setenv(f"{env}_API_KEY", "server-key")
    monkeypatch.setenv(f"{env}_MODEL", "vendor/model:free")
    return provider


def test_catalog_config(catalog):
    route = f"{catalog}/vendor/model:free"
    assert provider_config.resolved_litellm_model() == route
    assert provider_config.lab_cloud_llm_model_default() == route
    assert provider_config.lab_cloud_llm_model_excessive_agency() == route
    assert provider_config.get_openai_api_key({"openai_api_key": "sk-old"}) == "server-key"
    assert provider_config.resolve_provider("openai", True) == catalog
    assert provider_config.resolve_provider("ollama", True) == "ollama"
    assert provider_config.llm_ui_snapshot()["provider_prefix"] == catalog


def test_catalog_completion_routes(catalog, monkeypatch):
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])
    completion = Mock(return_value=response)
    monkeypatch.setattr(llm_chat.litellm, "completion", completion)
    assert llm_chat.chat_completion([], api_key="session-key") == "ok"
    llm_chat.completion_with_tools([], api_key="session-key", tools=[])
    llm_chat.completion_followup([], api_key="session-key")
    assert completion.call_count == 3
    for call in completion.call_args_list:
        assert call.kwargs["model"] == "openai/vendor/model:free"
        assert call.kwargs["api_key"] == "session-key"
        assert call.kwargs["api_base"] == {
            "openrouter": "https://openrouter.ai/api/v1",
            "opencode-go": "https://opencode.ai/inference/go/openai/v1",
        }[catalog]
    assert llm_chat.chat_completion([], api_key="session-key", model="gemini/other").startswith("Error:")
    assert completion.call_count == 3


def test_fetch_cloud_models(client, catalog, monkeypatch):
    response = Mock()
    response.json.return_value = {"data": [
        {"id": "vendor/chat:free"}, {"id": "another"}, {"id": "another"}, {}, None,
    ]}
    get = Mock(return_value=response)
    monkeypatch.setattr(requests, "get", get)
    result = client.post("/cloud-models", json={"provider": catalog, "api_key": "session-key"})
    assert result.get_json() == {"models": ["another", "vendor/chat:free"]}
    assert get.call_args.args[0] == {
        "openrouter": "https://openrouter.ai/api/v1/models/user?output_modalities=all",
        "opencode-go": "https://opencode.ai/inference/go/v1/models",
    }[catalog]
    assert get.call_args.kwargs["headers"] == {"Authorization": "Bearer session-key"}
    assert get.call_args.kwargs["allow_redirects"] is False
    get.side_effect = requests.Timeout("server-key")
    error = client.post("/cloud-models", json={})
    assert error.status_code == 504
    assert b"server-key" not in error.data


def test_save_catalog_model(client, catalog):
    result = client.post("/save-openai-api-key", json={"provider": catalog, "model": "openrouter/free"})
    assert result.get_json()["success"]
    with client.session_transaction() as saved:
        assert "server-key" not in str(dict(saved))
        assert saved[f"{catalog}_model"] == "openrouter/free"
    result = client.get("/check-openai-api-key").get_json()
    assert result["llm_ui"]["resolved_model"] == f"{catalog}/openrouter/free"
    assert result["has_key"]
    client.post("/save-openai-api-key", json={
        "provider": catalog, "model": "another", "api_key": "session-key",
    })
    with client.session_transaction() as saved:
        assert provider_config.get_openai_api_key(saved) == "session-key"


def test_catalog_keys_are_isolated(client, catalog, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-only")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "go-only")
    response = Mock()
    response.json.return_value = {"data": []}
    get = Mock(return_value=response)
    monkeypatch.setattr(requests, "get", get)
    for provider, key in [("openrouter", "router-only"), ("opencode-go", "go-only")]:
        result = client.post("/cloud-models", json={"provider": provider})
        assert result.get_json() == {"models": []}
        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {key}"
    monkeypatch.setattr(provider_config, "ALLOW_PRECONFIGURED_OPENAI_KEY", False)
    assert client.post("/cloud-models", json={}).status_code == 400
    assert client.post("/cloud-models", json={"provider": "unknown"}).status_code == 400
    assert get.call_count == 2


def test_catalog_without_default_model(catalog, monkeypatch):
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPENCODE_GO_MODEL", raising=False)
    assert provider_config.resolved_litellm_model() == ""
    assert provider_config.llm_ui_snapshot()["has_model_catalog"]
    completion = Mock()
    monkeypatch.setattr(llm_chat.litellm, "completion", completion)
    assert "Lab Setup" in llm_chat.chat_completion([], api_key="server-key")
    completion.assert_not_called()

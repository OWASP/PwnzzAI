from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from flask import Flask, session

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
        if catalog == "openrouter":
            assert "extra_headers" not in call.kwargs
        else:
            assert call.kwargs["extra_headers"]["x-opencode-session"]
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


def test_catalog_connection_error(catalog, monkeypatch):
    import socket

    def fail(**kwargs):
        raise RuntimeError("Connection error. private-key") from socket.gaierror("lookup failed")

    monkeypatch.setattr(llm_chat.litellm, "completion", fail)
    result = llm_chat.chat_completion([], api_key="private-key")
    assert provider_config.CLOUD_CATALOGS[catalog]["name"] in result
    assert "DNS" in result
    assert "private-key" not in result


@pytest.mark.parametrize("error, expected", [
    (requests.ConnectionError("Failed to resolve host private-key"), "DNS"),
    (requests.exceptions.SSLError("private-key"), "TLS"),
    (requests.exceptions.ProxyError("private-key"), "proxy"),
    (requests.ConnectionError("Network is unreachable"), "network route"),
    (requests.HTTPError("private-key", response=Mock(status_code=503)), "HTTP 503"),
    (ValueError("private-key"), "invalid model list"),
])
def test_model_list_errors(client, catalog, monkeypatch, error, expected):
    monkeypatch.setattr(requests, "get", Mock(side_effect=error))
    response = client.post("/cloud-models", json={"provider": catalog})
    assert response.status_code == 502
    assert expected in response.get_json()["error"]
    assert b"private-key" not in response.data


def test_opencode_go_session_headers(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "opencode-go")
    for name in ("LITELLM_MODEL", "OPENCODE_GO_API_KEY", "OPENCODE_GO_MODEL"):
        monkeypatch.delenv(name, raising=False)

    app = Flask(__name__)
    app.secret_key = "test"
    completion = Mock(return_value=SimpleNamespace(choices=[]))
    monkeypatch.setattr(llm_chat.litellm, "completion", completion)

    def chat():
        session["opencode-go_model"] = "deepseek"
        session["opencode-go_api_key"] = "session-key"
        key = provider_config.get_openai_api_key(session)
        llm_chat.chat_completion([], api_key=key)
        llm_chat.completion_with_tools([], api_key=key, tools=[])
        llm_chat.completion_followup([], api_key=key)
        return "ok"

    app.add_url_rule("/pizza", "pizza", chat)
    app.add_url_rule("/support", "support", chat)
    client = app.test_client()
    for browser, path in [(client, "/pizza"), (client, "/pizza"), (client, "/support"),
                          (app.test_client(), "/pizza")]:
        assert browser.get(path).status_code == 200

    headers = [call.kwargs["extra_headers"] for call in completion.call_args_list]
    assert len(headers) == 12
    assert all(header["User-Agent"] == "PwnzzAI" for header in headers)
    ids = [header["x-opencode-session"] for header in headers]
    assert ids[:6] == [ids[0]] * 6
    assert len(set(ids)) == 3
    assert all(value and "session-key" not in value for value in ids)

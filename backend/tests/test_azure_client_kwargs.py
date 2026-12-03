from agents import base


def test_key_sent_as_bearer_and_api_key_header(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://gw.example.com")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "k")
    kwargs = base._azure_client_kwargs()
    assert kwargs["api_key"] == "k"
    assert kwargs["default_headers"] == {"api-key": "k"}
    assert kwargs["base_url"] == "https://gw.example.com/openai/v1/"

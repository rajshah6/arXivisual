"""Text provider selection, independent of the Azure voice and vision clients."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import APIStatusError

from agents import base


@pytest.fixture
def routes(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "azure")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-6-luna")
    monkeypatch.setenv("OPENAI_TEXT_API_KEY", "direct")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    base._direct_client.cache_clear()
    sync, asynchronous = Mock(), Mock()
    monkeypatch.setattr(base, "_openai_classes", lambda: (sync, asynchronous))
    azure = Mock()
    monkeypatch.setattr(base, "_get_azure_client", lambda: azure)
    monkeypatch.setattr(base, "_get_azure_sync_client", lambda: azure)
    yield sync, asynchronous, azure
    base._direct_client.cache_clear()


def response(text):
    choice = Mock()
    choice.message.content = text
    return Mock(choices=[choice])


def rejection(code):
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return APIStatusError("refused", response=httpx.Response(code, request=req), body=None)


@pytest.mark.parametrize("is_async", [True, False])
@pytest.mark.parametrize("status", [200, 401, 403, 404, 429, 400])
async def test_direct_and_fallback(routes, is_async, status):
    sync, asynchronous, azure = routes
    factory = asynchronous if is_async else sync
    mock = AsyncMock if is_async else Mock
    direct = factory.return_value.chat.completions.create = mock(return_value=response("direct"))
    fallback = azure.chat.completions.create = mock(return_value=response("azure"))
    if status != 200:
        direct.side_effect = rejection(status)

    async def run():
        if is_async:
            return await base.call_llm("paper", json_mode=True)
        return base.call_llm_sync("paper", json_mode=True)

    if status == 400:
        with pytest.raises(APIStatusError):
            await run()
    else:
        assert await run() == ("direct" if status == 200 else "azure")
    factory.assert_called_once_with(
        api_key="direct", base_url="https://api.openai.com/v1", timeout=300.0, max_retries=0,
    )
    assert direct.call_args.kwargs["model"] == "gpt-6-luna"
    if status in (200, 400):
        fallback.assert_not_called()
    else:
        assert direct.call_args == fallback.call_args


@pytest.mark.parametrize("model,key", [("gpt-5-mini", "direct"), ("gpt-6-luna", "")])
async def test_azure_only(routes, monkeypatch, model, key):
    sync, asynchronous, azure = routes
    monkeypatch.setenv("OPENAI_TEXT_API_KEY", key)
    azure.chat.completions.create = AsyncMock(return_value=response("azure"))
    assert await base.call_llm("paper", model=model) == "azure"
    asynchronous.assert_not_called()
    sync.assert_not_called()

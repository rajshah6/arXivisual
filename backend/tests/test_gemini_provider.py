"""Gemini provider: selection, request shape, visual QA routing, TTS default.

Gemini is reached through Google's OpenAI-compatible endpoint with the same
OpenAI SDK client as Azure, so these tests pin what differs: how it is
selected, which model id is sent, ``max_tokens`` instead of
``max_completion_tokens``, and the gTTS narration default. No network.
"""

from types import SimpleNamespace

import pytest

from agents import base, visual_qa
from rendering.sandbox_env import is_secret_env_name

PROVIDER_VARS = (
    "LLM_PROVIDER",
    "AZURE_OPENAI_API_KEY",
    "AZURE_OPENAI_ENDPOINT",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_REASONING_EFFORT",
    "GEMINI_BASE_URL",
    "DEDALUS_API_KEY",
    "OPENAI_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


@pytest.fixture
def gemini_env(monkeypatch):
    for var in PROVIDER_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(base, "_gemini_async_client", None)
    monkeypatch.setattr(base, "_gemini_sync_client", None)
    base._checked_effort.cache_clear()
    yield monkeypatch
    base._checked_effort.cache_clear()


# --- provider selection ------------------------------------------------------

def test_gemini_key_alone_selects_gemini(gemini_env):
    assert base.get_provider() == "gemini"


def test_azure_still_wins_auto_detection(gemini_env):
    gemini_env.setenv("AZURE_OPENAI_API_KEY", "k")
    gemini_env.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    assert base.get_provider() == "azure"


def test_explicit_gemini_overrides_azure(gemini_env):
    gemini_env.setenv("AZURE_OPENAI_API_KEY", "k")
    gemini_env.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    gemini_env.setenv("LLM_PROVIDER", "gemini")
    assert base.get_provider() == "gemini"


def test_gemini_beats_dedalus(gemini_env):
    gemini_env.setenv("DEDALUS_API_KEY", "d")
    assert base.get_provider() == "gemini"


def test_explicit_gemini_without_key_fails_clearly(gemini_env):
    gemini_env.delenv("GEMINI_API_KEY")
    gemini_env.setenv("LLM_PROVIDER", "gemini")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        base.get_provider()


def test_unknown_provider_lists_gemini(gemini_env):
    gemini_env.setenv("LLM_PROVIDER", "bogus")
    with pytest.raises(RuntimeError, match="gemini"):
        base.get_provider()


# --- model mapping -----------------------------------------------------------

@pytest.mark.parametrize("requested", [None, "", "gpt-5", "gpt-5-mini", "claude-sonnet-4-5", "anthropic/x"])
def test_non_gemini_names_map_to_the_default_model(gemini_env, requested):
    assert base.resolve_model(requested, "gemini") == base.DEFAULT_GEMINI_MODEL


def test_gemini_model_env_overrides_default(gemini_env):
    gemini_env.setenv("GEMINI_MODEL", "gemini-3-flash-preview")
    assert base.resolve_model("gpt-5-mini", "gemini") == "gemini-3-flash-preview"
    assert base.get_model_name() == "gemini-3-flash-preview"


def test_explicit_gemini_ids_pass_through(gemini_env):
    assert base.resolve_model("gemini-3.8-flash", "gemini") == "gemini-3.8-flash"


# --- request shape -----------------------------------------------------------

def _kwargs(**overrides):
    args = dict(model=None, prompt="hi", system_prompt="sys", max_tokens=100,
                json_mode=False, reasoning_effort=None)
    args.update(overrides)
    return base._compat_request_kwargs("gemini", **args)


def test_request_uses_max_tokens_with_reasoning_headroom(gemini_env):
    kwargs = _kwargs()
    assert "max_completion_tokens" not in kwargs
    assert kwargs["max_tokens"] == 100 + base._AZURE_REASONING_HEADROOM
    assert kwargs["model"] == base.DEFAULT_GEMINI_MODEL
    assert kwargs["messages"][0] == {"role": "system", "content": "sys"}


def test_json_mode_requests_a_json_object(gemini_env):
    assert _kwargs(json_mode=True)["response_format"] == {"type": "json_object"}


def test_reasoning_effort_reads_the_gemini_setting(gemini_env):
    gemini_env.setenv("AZURE_OPENAI_REASONING_EFFORT", "high")
    gemini_env.setenv("GEMINI_REASONING_EFFORT", "medium")
    assert _kwargs()["reasoning_effort"] == "medium"


def test_reasoning_effort_defaults_low_and_rejects_non_portable(gemini_env):
    assert _kwargs()["reasoning_effort"] == "low"
    gemini_env.setenv("GEMINI_REASONING_EFFORT", "xhigh")
    assert _kwargs()["reasoning_effort"] == "low"


def test_azure_request_shape_is_unchanged(gemini_env):
    kwargs = base._compat_request_kwargs("azure", "gpt-5-mini", "hi", "", 100, False, None)
    assert kwargs["max_completion_tokens"] == 100 + base._AZURE_REASONING_HEADROOM
    assert "max_tokens" not in kwargs


def test_client_targets_the_gemini_endpoint_with_retries(gemini_env):
    client = base.get_compat_client("gemini")
    assert str(client.base_url) == base.DEFAULT_GEMINI_BASE_URL
    assert client.api_key == "test-gemini-key"
    assert client.max_retries == base._GEMINI_MAX_RETRIES


async def test_call_llm_routes_to_the_gemini_client(gemini_env):
    seen = {}

    async def create(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    gemini_env.setattr(base, "_gemini_async_client", fake)
    assert await base.call_llm("hello", model="gpt-5", json_mode=True) == "ok"
    assert seen["model"] == base.DEFAULT_GEMINI_MODEL
    assert seen["response_format"] == {"type": "json_object"}
    assert "max_completion_tokens" not in seen


def test_call_llm_sync_routes_to_the_gemini_client(gemini_env):
    seen = {}

    def create(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    gemini_env.setattr(base, "_gemini_sync_client", fake)
    assert base.call_llm_sync("hello") == "ok"
    assert seen["model"] == base.DEFAULT_GEMINI_MODEL


# --- visual QA ---------------------------------------------------------------

def test_visual_qa_requests_adapt_to_gemini(gemini_env):
    judge = visual_qa.judge_request([b"png"], provider="gemini")
    repair = visual_qa.repair_request("code", ["overlap"], [b"png"], provider="gemini")
    for kwargs, cap in ((judge, 4096), (repair, 16000)):
        assert kwargs["model"] == base.DEFAULT_GEMINI_MODEL
        assert kwargs["max_tokens"] == cap
        assert "max_completion_tokens" not in kwargs


def test_visual_qa_azure_requests_are_unchanged():
    judge = visual_qa.judge_request([b"png"])
    assert judge["max_completion_tokens"] == 4096
    assert judge["model"] == visual_qa.VISUAL_QA_MODEL


async def test_judge_video_uses_the_gemini_client(gemini_env):
    seen = {}

    async def create(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"has_overlap": false, "has_cutoff": false, "has_arrow_collision": false, '
                    '"severity": "none", "issues": []}'
        ))])

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    gemini_env.setattr(base, "_gemini_async_client", fake)
    gemini_env.setattr(visual_qa, "sample_frames", lambda _video: [b"png"])
    verdict = await visual_qa.judge_video(b"video", "viz_test_1")
    assert verdict is not None
    assert verdict.judge_model == base.DEFAULT_GEMINI_MODEL
    assert seen["max_tokens"] == 4096


# --- narration and sandbox ---------------------------------------------------

def test_gemini_only_setup_narrates_with_gtts(gemini_env):
    assert base.default_tts_service() == "gtts"


def test_a_real_openai_key_keeps_openai_tts(gemini_env):
    gemini_env.setenv("OPENAI_API_KEY", "sk-test")
    assert base.default_tts_service() == "openai"


def test_azure_keeps_openai_tts(gemini_env):
    gemini_env.setenv("LLM_PROVIDER", "azure")
    gemini_env.setenv("AZURE_OPENAI_API_KEY", "k")
    gemini_env.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    assert base.default_tts_service() == "openai"


def test_no_provider_does_not_raise_for_tts_default(gemini_env):
    gemini_env.delenv("GEMINI_API_KEY")
    assert base.default_tts_service() == "openai"


@pytest.mark.parametrize("name", ["GEMINI_API_KEY", "GEMINI_BASE_URL", "GEMINI_MODEL"])
def test_gemini_settings_never_reach_generated_code(name):
    assert is_secret_env_name(name)

"""Base agent class with provider-switchable LLM support (Azure OpenAI / Dedalus)."""

import functools
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from openai import APIStatusError

logger = logging.getLogger(__name__)

# Load .env file if it exists
try:
    from dotenv import load_dotenv
    env_path = Path(__file__).parent.parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)
except ImportError:
    pass  # python-dotenv not installed, use system env vars


# Default model per provider. For Azure this is the *deployment name* you
# created in Azure AI Foundry (defaults to the model name, e.g. "gpt-5").
DEFAULT_DEDALUS_MODEL = "claude-sonnet-4-5"


def _azure_deployment() -> str:
    return os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-5")


# GPT-5 reasoning tokens count against max_completion_tokens. Agents size
# max_tokens for the *visible* answer, so give the model extra room to think
# or it can return an empty message after exhausting the cap on reasoning.
_AZURE_REASONING_HEADROOM = 4096

# The only reasoning_effort values that BOTH model families we deploy accept:
# gpt-6-luna rejects "minimal" and gpt-5-mini rejects "none" / "xhigh"
# (Microsoft Learn, "Azure OpenAI reasoning models", as of 2026-10-08). Any
# other value 400s on one side, which breaks either the luna cut-over or the
# rollback to gpt-5-mini — both of which are an env-var flip, no new image.
PORTABLE_REASONING_EFFORTS = ("low", "medium", "high")


@functools.lru_cache(maxsize=32)
def _checked_effort(env_var: str, raw: str, default: str) -> str:
    # Cached so a bad value warns once per process, not on every LLM call.
    value = raw.strip().lower()
    if value in PORTABLE_REASONING_EFFORTS:
        return value
    logger.warning(
        "%s=%r is not portable across gpt-5-mini and gpt-6-luna (allowed: %s) — using %r",
        env_var, raw, " | ".join(PORTABLE_REASONING_EFFORTS), default,
    )
    return default


def portable_reasoning_effort(env_var: str, default: str) -> str:
    """``env_var`` as a reasoning_effort both deployed models accept.

    Unset gives ``default``; an invalid value logs a warning and gives
    ``default`` instead of failing every request with a 400.
    """
    raw = os.environ.get(env_var)
    if raw is None:
        return default
    return _checked_effort(env_var, raw, default)


def pipeline_reasoning_effort() -> str:
    """The effort every Azure call sends unless the caller pins its own.

    AZURE_OPENAI_REASONING_EFFORT, default low (production sets medium in
    infra/container_apps.tf). The single place that default lives: a
    per-agent setting that "inherits the pipeline effort when unset" (the
    voiceover judge) must call this rather than repeat the literal, or the
    two drift the day the default changes.
    """
    return portable_reasoning_effort("AZURE_OPENAI_REASONING_EFFORT", "low")


def _detect_provider() -> str:
    """Resolve the LLM provider from env: LLM_PROVIDER wins, else auto-detect."""
    explicit = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if explicit == "azure":
        _require_azure_env()
        return "azure"
    if explicit == "dedalus":
        _require_dedalus_env()
        return "dedalus"
    if explicit:
        raise RuntimeError(
            f"Unknown LLM_PROVIDER={explicit!r}. Use 'azure' or 'dedalus'."
        )

    if os.environ.get("AZURE_OPENAI_API_KEY") and os.environ.get("AZURE_OPENAI_ENDPOINT"):
        return "azure"
    if os.environ.get("DEDALUS_API_KEY"):
        return "dedalus"
    raise RuntimeError(
        "No LLM provider configured. Set AZURE_OPENAI_API_KEY + AZURE_OPENAI_ENDPOINT "
        "(Azure OpenAI, GPT-5 family) or DEDALUS_API_KEY (Dedalus)."
    )


def _require_azure_env() -> None:
    missing = [
        k for k in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT")
        if not os.environ.get(k)
    ]
    if missing:
        raise RuntimeError(f"LLM_PROVIDER=azure but missing env vars: {', '.join(missing)}")


def _require_dedalus_env() -> None:
    if not os.environ.get("DEDALUS_API_KEY"):
        raise RuntimeError("LLM_PROVIDER=dedalus but DEDALUS_API_KEY is not set.")


def get_provider() -> str:
    """Get the current provider name (validates env on every call)."""
    return _detect_provider()


# ---------------------------------------------------------------------------
# Azure OpenAI (GPT-5 family) — billed against Azure / Microsoft credits
# ---------------------------------------------------------------------------

_azure_async_client = None
_azure_sync_client = None


def _langfuse_enabled() -> bool:
    """Langfuse tracing is on when both project keys are present in the env."""
    return bool(
        os.environ.get("LANGFUSE_PUBLIC_KEY")
        and os.environ.get("LANGFUSE_SECRET_KEY")
    )


def _openai_classes():
    """Return (OpenAI, AsyncOpenAI) classes.

    When Langfuse is configured, return its drop-in wrappers so every LLM call
    is traced automatically (model, token usage, cost, latency). The wrapper
    imports must happen AFTER env vars are loaded — hence the deferred import.
    Falls back to the plain SDK when Langfuse isn't configured (local dev).
    """
    if _langfuse_enabled():
        from langfuse.openai import AsyncOpenAI, OpenAI
    else:
        from openai import AsyncOpenAI, OpenAI
    return OpenAI, AsyncOpenAI


def _azure_base_url() -> str:
    endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
    return f"{endpoint}/openai/v1/"


def _get_azure_client():
    global _azure_async_client  # noqa: PLW0603 — lazy singleton cache
    if _azure_async_client is None:
        _, AsyncOpenAI = _openai_classes()
        _azure_async_client = AsyncOpenAI(
            base_url=_azure_base_url(),
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            timeout=300.0,  # 5 min — large paper summarization needs headroom
        )
    return _azure_async_client


def _get_azure_sync_client():
    global _azure_sync_client  # noqa: PLW0603 — lazy singleton cache
    if _azure_sync_client is None:
        OpenAI, _ = _openai_classes()
        _azure_sync_client = OpenAI(
            base_url=_azure_base_url(),
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            timeout=300.0,
        )
    return _azure_sync_client


@functools.lru_cache(maxsize=2)
def _direct_client(*, asynchronous: bool):
    """Keep the worker's text credential separate from voiceover subprocesses."""
    sync_client, async_client = _openai_classes()
    factory = async_client if asynchronous else sync_client
    return factory(
        api_key=os.environ["OPENAI_TEXT_API_KEY"],
        base_url="https://api.openai.com/v1",
        timeout=300.0,
        max_retries=0,
    )


def _use_direct(model: str) -> bool:
    return model == "gpt-6-luna" and bool(os.getenv("OPENAI_TEXT_API_KEY", "").strip())


def _check_fallback(exc: APIStatusError) -> None:
    # Retry explicit access/quota refusals. A timeout could already have
    # incurred charges, and replaying a malformed request won't fix it.
    if exc.status_code not in (401, 403, 404, 429):
        raise exc
    logger.warning("OpenAI refused text request (HTTP %d), falling back to Azure", exc.status_code)


def _azure_model(model: str | None) -> str:
    """Map a requested model to an Azure deployment name.

    Claude model names (the old Dedalus defaults) map to the configured
    GPT-5 deployment; explicit gpt-* names pass through.
    """
    if not model or model.startswith("claude") or "/" in model:
        return _azure_deployment()
    return model


def _azure_request_kwargs(
    model: str,
    prompt: str,
    system_prompt: str,
    max_tokens: int,
    json_mode: bool = False,
    reasoning_effort: str | None = None,
) -> dict:
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    kwargs: dict = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max_tokens + _AZURE_REASONING_HEADROOM,
    }
    if json_mode:
        # The API then guarantees a parseable JSON object — ~4% of papers lost
        # a section's candidates and ~6% a planned visualization to unparseable
        # output (unescaped backslashes, stray quotes) before this.
        kwargs["response_format"] = {"type": "json_object"}
    # low | medium | high only (PORTABLE_REASONING_EFFORTS): "minimal" breaks
    # gpt-6-luna and "none"/"xhigh" break gpt-5-mini. A caller may pin its
    # own, already-validated effort (the voiceover judge does); otherwise the
    # pipeline-wide setting applies.
    kwargs["reasoning_effort"] = reasoning_effort or pipeline_reasoning_effort()
    return kwargs


# ---------------------------------------------------------------------------
# Dedalus (legacy fallback)
# ---------------------------------------------------------------------------

_dedalus_runner = None


def _get_dedalus_runner():
    """Get or create the shared DedalusRunner instance."""
    global _dedalus_runner  # noqa: PLW0603 — lazy singleton cache
    if _dedalus_runner is None:
        from dedalus_labs import AsyncDedalus, DedalusRunner
        client = AsyncDedalus(
            timeout=300.0,  # 5 min — large paper summarization needs headroom
        )
        _dedalus_runner = DedalusRunner(client, verbose=False)
    return _dedalus_runner


def _dedalus_model(model: str) -> str:
    """Convert bare model name to Dedalus format (anthropic/model-name)."""
    if "/" in model:
        return model
    return f"anthropic/{model}"


def _get_client() -> None:
    """Compatibility shim: agents don't hold a direct SDK client."""
    return None


def get_model_name(model: str | None = None) -> str:
    """Get the model name for the active provider."""
    if model:
        return model
    if get_provider() == "azure":
        return _azure_deployment()
    return DEFAULT_DEDALUS_MODEL


# ---------------------------------------------------------------------------
# Standalone LLM call helpers (usable outside BaseAgent, e.g. validators)
# ---------------------------------------------------------------------------

def _with_trace_name(kwargs: dict, name: str | None) -> dict:
    """Attach a Langfuse generation name — only when tracing is on, since the
    plain OpenAI client rejects the unknown ``name`` kwarg."""
    if name and _langfuse_enabled():
        kwargs["name"] = name
    return kwargs


async def call_llm(
    prompt: str,
    model: str | None = None,
    system_prompt: str = "",
    max_tokens: int = 4096,
    name: str | None = None,
    json_mode: bool = False,
    reasoning_effort: str | None = None,
) -> str:
    """Async LLM call routed through the configured provider.

    ``reasoning_effort`` (low | medium | high, validated by the caller) pins
    this call's effort; None uses AZURE_OPENAI_REASONING_EFFORT. Dedalus has
    no equivalent and ignores it.
    """
    provider = get_provider()
    input_words = len(prompt.split())
    t0 = time.monotonic()

    if provider == "azure":
        resolved = _azure_model(model)
        route = "openai" if _use_direct(resolved) else "azure"
        logger.info(f"[LLM] Calling {route}/{resolved} ({input_words} input words, max_tokens={max_tokens})")
        kwargs = _with_trace_name(
            _azure_request_kwargs(resolved, prompt, system_prompt, max_tokens, json_mode, reasoning_effort),
            name,
        )
        try:
            if route == "openai":
                try:
                    resp = await _direct_client(asynchronous=True).chat.completions.create(**kwargs)
                except APIStatusError as exc:
                    _check_fallback(exc)
                    route = "azure"
            if route == "azure":
                resp = await _get_azure_client().chat.completions.create(**kwargs)
            output = resp.choices[0].message.content or ""
            elapsed = time.monotonic() - t0
            logger.info(f"[LLM] {route}/{resolved} responded in {elapsed:.1f}s ({len(output.split())} output words)")
            return output
        except Exception as e:
            elapsed = time.monotonic() - t0
            logger.error(f"[LLM] {route}/{resolved} FAILED after {elapsed:.1f}s: {type(e).__name__}")
            raise

    dedalus_model = _dedalus_model(model or DEFAULT_DEDALUS_MODEL)
    if json_mode:
        logger.warning("[LLM] json_mode requested but the Dedalus provider cannot enforce it; relying on the prompt")
    logger.info(f"[LLM] Calling {dedalus_model} ({input_words} input words, max_tokens={max_tokens})")
    try:
        runner = _get_dedalus_runner()
        result = await runner.run(
            input=prompt,
            model=dedalus_model,
            instructions=system_prompt,
            max_tokens=max_tokens,
        )
        elapsed = time.monotonic() - t0
        output = result.final_output or ""
        logger.info(f"[LLM] {dedalus_model} responded in {elapsed:.1f}s ({len(output.split())} output words)")
        return output
    except Exception as e:
        elapsed = time.monotonic() - t0
        logger.error(f"[LLM] {dedalus_model} FAILED after {elapsed:.1f}s: {type(e).__name__}: {e}")
        raise


def call_llm_sync(
    prompt: str,
    model: str | None = None,
    system_prompt: str = "",
    max_tokens: int = 4096,
    name: str | None = None,
    json_mode: bool = False,
    reasoning_effort: str | None = None,
) -> str:
    """Synchronous LLM call routed through the configured provider (see call_llm)."""
    provider = get_provider()

    if provider == "azure":
        resolved = _azure_model(model)
        kwargs = _with_trace_name(
            _azure_request_kwargs(resolved, prompt, system_prompt, max_tokens, json_mode, reasoning_effort),
            name,
        )
        if _use_direct(resolved):
            try:
                resp = _direct_client(asynchronous=False).chat.completions.create(**kwargs)
                return resp.choices[0].message.content or ""
            except APIStatusError as exc:
                _check_fallback(exc)
        resp = _get_azure_sync_client().chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""
    if json_mode:
        logger.warning("[LLM] json_mode requested but the Dedalus provider cannot enforce it; relying on the prompt")

    import asyncio

    runner = _get_dedalus_runner()
    result = asyncio.run(runner.run(
        input=prompt,
        model=_dedalus_model(model or DEFAULT_DEDALUS_MODEL),
        instructions=system_prompt,
        max_tokens=max_tokens,
    ))
    return result.final_output or ""


# An escaped pair is consumed whole (first alternative) so its second
# backslash is never mistaken for a lone one — the old lookahead-only pattern
# turned a correctly escaped \\alpha into \\\alpha and could never salvage a
# compliant reply that also had a trailing comma. \u counts as an escape only
# when four hex digits follow.
_BACKSLASH_RE = re.compile(r'\\\\|\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4})')
# String literals are matched (and kept) by the first alternative so a comma
# INSIDE a string value ("a, ]") is never mistaken for a trailing comma.
_STRING_OR_TRAILING_COMMA_RE = re.compile(r'("(?:[^"\\]|\\.)*")|,\s*([}\]])')


def repair_json_text(text: str) -> str:
    """Best-effort repair of LLM JSON: escape LONE backslashes (LaTeX inside
    strings: \\alpha -> \\\\alpha; already-escaped pairs untouched) and drop
    trailing commas outside string literals. Idempotent on valid JSON."""
    # Both cases map to an escaped pair: a matched pair stays a pair, a lone
    # backslash becomes one.
    repaired = _BACKSLASH_RE.sub("\\\\\\\\", text)
    return _STRING_OR_TRAILING_COMMA_RE.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), repaired)


_JSON_RETRY_SUFFIX = (
    "\n\nYour previous reply was not valid JSON. Return ONLY a valid JSON object. "
    "Escape every backslash inside strings as \\\\ and every double quote as \\\"."
)


def parse_json_response(content: str) -> dict:
    """JSON from a model reply: fenced or bare, with lenient repair as the
    last resort. Raises ValueError with the reply head on failure."""
    candidates = []
    for pattern in (r"```json\s*([\s\S]*?)\s*```", r"```\s*([\s\S]*?)\s*```"):
        m = re.search(pattern, content)
        if m:
            candidates.append(m.group(1).strip())
    candidates.append(content.strip())
    for cand in candidates:
        for text in (cand, repair_json_text(cand)):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                continue
    raise ValueError(f"Failed to parse JSON from response: {content[:500]}")


async def call_llm_json(
    prompt: str,
    *,
    model: str | None = None,
    system_prompt: str = "",
    max_tokens: int = 4096,
    name: str | None = None,
) -> dict:
    """JSON-mode call with one repair retry — the single implementation the
    agents and the ingestion organizer share (two copies had already drifted:
    one retry suffix forgot the double-quote rule)."""
    text = await call_llm(prompt, model=model, system_prompt=system_prompt,
                          max_tokens=max_tokens, name=name, json_mode=True)
    try:
        return parse_json_response(text)
    except ValueError as first:
        logger.warning("%s returned unparseable JSON; retrying once", name or "llm")
        text = await call_llm(prompt + _JSON_RETRY_SUFFIX, model=model, system_prompt=system_prompt,
                              max_tokens=max_tokens, name=name, json_mode=True)
        try:
            return parse_json_response(text)
        except ValueError as second:
            raise second from first


class BaseAgent:
    """
    Base class for all AI agents in the pipeline.

    Provider is selected via env: Azure OpenAI (AZURE_OPENAI_*) or
    Dedalus (DEDALUS_API_KEY). See _detect_provider().
    """

    def __init__(
        self,
        prompt_file: str,
        model: str | None = None,
        max_tokens: int = 4096,
        system_prompt_file: str = "system/manim_reference.md",
    ):
        self._provider = get_provider()
        self.model = get_model_name(model)
        self.max_tokens = max_tokens
        # Only the code generator needs the 17KB Manim reference; the JSON
        # agents (analyzer, planner) get a short analyst persona instead.
        self.system_prompt = self._load_system_prompt(system_prompt_file)
        self.prompt_template = self._load_prompt(prompt_file)
        # Readable Langfuse generation name, e.g. "manim_generator"
        self._trace_name = Path(prompt_file).stem

        # Keep self.client for any code that still references it directly
        self.client = _get_client()

        # Log active provider
        if self._provider == "azure":
            print(f"☁️  Azure OpenAI → {_azure_model(self.model)}")
        else:
            print(f"🔮 Dedalus SDK → anthropic/{self.model}")

    def _get_prompts_dir(self) -> Path:
        """Get the prompts directory path."""
        return Path(__file__).parent.parent / "prompts"

    def _load_system_prompt(self, relative: str = "system/manim_reference.md") -> str:
        """Load a system prompt file from the prompts directory ('' if absent)."""
        path = self._get_prompts_dir() / relative
        if path.exists():
            return path.read_text()
        return ""

    def _load_prompt(self, filename: str) -> str:
        """Load a prompt template file."""
        path = self._get_prompts_dir() / filename
        if not path.exists():
            raise FileNotFoundError(f"Prompt file not found: {path}")
        return path.read_text()

    def _format_prompt(self, **kwargs: Any) -> str:
        """
        Format the prompt template with provided variables.

        Uses str.replace() instead of str.format() to avoid issues with
        content containing curly braces (like LaTeX's \\begin{pmatrix}).
        Also handles {{ and }} escape sequences like str.format() does.
        """
        # Mark the TEMPLATE's escaped braces before substitution: doing the
        # unescape afterwards rewrote substituted content too (LaTeX like
        # \\frac{{a}} inside a section became \\frac{a}).
        result = self.prompt_template.replace("{{", "\x00LB\x00").replace("}}", "\x00RB\x00")

        for key, value in kwargs.items():
            placeholder = "{" + key + "}"
            result = result.replace(placeholder, str(value))

        return result.replace("\x00LB\x00", "{").replace("\x00RB\x00", "}")

    def _parse_json_response(self, content: str) -> dict:
        """See module-level parse_json_response (single implementation)."""
        return parse_json_response(content)

    async def _call_llm_json(self, prompt: str, **kwargs: Any) -> dict:
        """JSON-mode call with one repair retry (see module-level call_llm_json):
        a malformed reply used to drop a section's candidates or a planned
        visualization permanently."""
        return await call_llm_json(
            prompt,
            model=kwargs.get("model", self.model),
            system_prompt=kwargs.get("system_prompt") or self.system_prompt,
            max_tokens=kwargs.get("max_tokens", self.max_tokens),
            name=self._trace_name,
        )

    def _extract_code_block(self, content: str, language: str = "python") -> str:
        """
        Extract code from a markdown code block.

        Args:
            content: Response content
            language: Language tag to look for

        Returns:
            Extracted code or empty string
        """
        # Try language-specific block first
        pattern = rf"```{language}\s*([\s\S]*?)\s*```"
        match = re.search(pattern, content)
        if match:
            return match.group(1).strip()

        # Try generic code block
        pattern = r"```\s*([\s\S]*?)\s*```"
        match = re.search(pattern, content)
        if match:
            return match.group(1).strip()

        # Return content as-is if no code blocks found
        return content.strip()

    # ------------------------------------------------------------------
    # LLM call helpers — route to the active provider
    # ------------------------------------------------------------------

    async def _call_llm(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> str:
        """Call the LLM via the configured provider (async)."""
        return await call_llm(
            prompt=prompt,
            model=self.model,
            system_prompt=system_prompt or self.system_prompt,
            max_tokens=max_tokens or self.max_tokens,
            name=self._trace_name,
            json_mode=json_mode,
        )

    def _call_llm_sync(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Call the LLM via the configured provider (sync)."""
        return call_llm_sync(
            prompt=prompt,
            model=self.model,
            system_prompt=system_prompt or self.system_prompt,
            max_tokens=max_tokens or self.max_tokens,
            name=self._trace_name,
        )

    # ------------------------------------------------------------------
    # Default run methods
    # ------------------------------------------------------------------

    async def run(self, **kwargs: Any) -> dict:
        """
        Run the agent with the given parameters.

        This method should be overridden by subclasses for specific behavior.
        Default implementation formats the prompt and returns parsed JSON.
        """
        prompt = self._format_prompt(**kwargs)
        text = await self._call_llm(prompt)
        return self._parse_json_response(text)

    def run_sync(self, **kwargs: Any) -> dict:
        """Synchronous version of run() for testing."""
        prompt = self._format_prompt(**kwargs)
        text = self._call_llm_sync(prompt)
        return self._parse_json_response(text)

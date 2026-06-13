"""Adapter factory — turn a roster spec into a Band framework adapter.

Band's value proposition is that each agent can run on a *different* framework
and model while still collaborating in one room. This module is the single
place that knows how to construct each adapter, so adding a framework (LangGraph,
Pydantic AI, Google ADK, ...) is a one-function change.

Verified against the Codeband reference implementation:
  * ``from band.adapters import ClaudeSDKAdapter, CodexAdapter``
  * ``from band.core.types import AdapterFeatures, Capability, Emit``
The adapter object is then passed to ``Agent.create(adapter=...)`` (see
orchestration/runner.py).
"""

from __future__ import annotations

from pathlib import Path

_PROMPTS = Path(__file__).parent.parent / "prompts"


_SPECIALIST_PROTOCOL = "_specialist_protocol.md"


def load_prompt(
    filename: str, identity_section: str = "", *, with_protocol: bool = False
) -> str:
    parts: list[str] = []
    if with_protocol:
        parts.append((_PROMPTS / _SPECIALIST_PROTOCOL).read_text(encoding="utf-8"))
    parts.append((_PROMPTS / filename).read_text(encoding="utf-8"))
    if identity_section:
        parts.append(identity_section)
    return "\n\n".join(parts)


def build_adapter(
    framework: str,
    model: str,
    system_prompt: str,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
):
    """Return a Band framework adapter for the given framework/model.

    These agents *reason*; they don't touch a code workspace, so filesystem
    tools stay off. Memory + execution reporting are enabled so deliberation
    shows up in Band's unified audit trail.

    Four backends, three frameworks — this is the cross-framework story:
      * claude_sdk  -> Claude SDK adapter      (Anthropic)
      * codex       -> Codex adapter           (OpenAI)
      * aimlapi     -> Pydantic AI adapter ->  AI/ML API gateway (OpenAI-compatible)
      * featherless -> Pydantic AI adapter ->  Featherless open-weight models
    """
    if framework == "claude_sdk":
        from band.adapters import ClaudeSDKAdapter

        # No workspace -> no .claude/settings.json; only MCP tools (Band's
        # discovery/participant/memory tools) are available, everything else
        # is denied. Same posture the Codeband Conductor uses.
        return ClaudeSDKAdapter(
            model=model,
            custom_section=system_prompt,
            permission_mode="dontAsk",  # type: ignore[arg-type]
            approval_mode=None,
            enable_execution_reporting=True,
            enable_memory_tools=True,
        )

    if framework == "codex":
        import tempfile

        from band.adapters import CodexAdapter
        from band.adapters.codex import CodexAdapterConfig
        from band.core.types import AdapterFeatures, Capability, Emit

        # Codex has no "disable filesystem tools" switch; isolate it in a
        # throwaway read-only sandbox so it can't touch anything real.
        scratch = tempfile.mkdtemp(prefix="tumorboard-codex-")
        config = CodexAdapterConfig(
            model=model,
            system_prompt=system_prompt,
            approval_policy="never",
            approval_mode=None,
            cwd=scratch,
            sandbox="read-only",
        )
        return CodexAdapter(
            config=config,
            features=AdapterFeatures(
                capabilities={Capability.MEMORY},
                emit={Emit.EXECUTION, Emit.TASK_EVENTS},
            ),
        )

    if framework in ("aimlapi", "featherless"):
        if not base_url or not api_key:
            raise ValueError(
                f"Framework '{framework}' needs base_url + api_key. Check the "
                "provider keys in your .env (AIMLAPI_API_KEY / FEATHERLESS_API_KEY)."
            )
        return _openai_compatible_adapter(
            framework, model, system_prompt, base_url, api_key
        )

    raise ValueError(
        f"Unknown framework '{framework}'. Supported: claude_sdk, codex, "
        "aimlapi, featherless. Add others in agents/base.py:build_adapter()."
    )


def _openai_compatible_adapter(
    provider_name: str, model: str, system_prompt: str, base_url: str, api_key: str
):
    """Bridge any OpenAI-compatible provider into Band via the Pydantic AI adapter.

    AI/ML API (https://api.aimlapi.com/v1) and Featherless
    (https://api.featherless.ai/v1) both speak the OpenAI chat-completions API,
    so we build an OpenAIChatModel pointed at the provider's base_url and hand
    it to Band's PydanticAIAdapter. Same room, same protocol — just a different
    model family, which is the entire point of running the safety gate and the
    pathology read on independent providers.
    """
    try:
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider
    except ImportError as e:  # pragma: no cover
        raise ImportError(
            "pydantic-ai is required for OpenAI-compatible providers. Install "
            "with: pip install 'pydantic-ai-slim[openai]'  (or the full "
            "'pydantic-ai')."
        ) from e

    try:
        from band.adapters import PydanticAIAdapter
    except ImportError as e:  # pragma: no cover
        raise ImportError(
            "Band's Pydantic AI adapter is unavailable. Install the extra: "
            "pip install 'band-sdk[pydantic-ai]'."
        ) from e

    pyd_model = OpenAIChatModel(
        model,
        provider=OpenAIProvider(base_url=base_url, api_key=api_key),
    )
    # Use custom_section (not system_prompt) so Band prepends the agent's
    # identity line and base instructions (tool usage, mention format, etc.).
    return PydanticAIAdapter(model=pyd_model, custom_section=system_prompt)

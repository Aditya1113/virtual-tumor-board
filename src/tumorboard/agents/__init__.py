"""Agent construction.

A single function turns a roster ``key`` into a ready-to-run Band adapter by
loading that role's system prompt and selecting the framework/model. The
clinical *behaviour* lives entirely in the prompt files under ``prompts/`` plus
the shared protocol — there's no per-role Python class, which keeps every
specialist consistent and the wire contract uniform.
"""

from __future__ import annotations

from tumorboard.agents.base import build_adapter, load_prompt
from tumorboard.config import TumorBoardConfig
from tumorboard.models import Role
from tumorboard.roster import ROSTER_BY_KEY, AgentSpec

__all__ = ["build_adapter_for", "agent_spec"]

# Roles that share the specialist input/output protocol prefix.
_SPECIALIST_ROLES = {
    Role.RADIOLOGY,
    Role.PATHOLOGY,
    Role.MEDICAL_ONCOLOGY,
    Role.SURGERY,
}


def agent_spec(key: str) -> AgentSpec:
    if key not in ROSTER_BY_KEY:
        raise KeyError(
            f"Unknown agent key '{key}'. Known: {', '.join(ROSTER_BY_KEY)}"
        )
    return ROSTER_BY_KEY[key]


def build_adapter_for(key: str, config: TumorBoardConfig, identity_section: str = ""):
    """Build the Band adapter for one roster agent."""
    spec = agent_spec(key)
    model = config.model_for(key, spec.model)
    prompt = load_prompt(
        spec.prompt_file,
        identity_section=identity_section,
        with_protocol=spec.role in _SPECIALIST_ROLES,
    )

    # OpenAI-compatible providers (AI/ML API, Featherless) need a base_url + key.
    base_url = api_key = None
    provider = config.provider_for(spec.framework)
    if provider is not None:
        base_url, api_key = provider.base_url, provider.api_key()

    return build_adapter(
        spec.framework, model, prompt, base_url=base_url, api_key=api_key
    )

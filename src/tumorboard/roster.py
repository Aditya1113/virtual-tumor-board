"""The agent roster — the board's directory.

Each entry is one agent on Band. The ``description`` is what peer discovery
(``band_lookup_peers``) returns, so it must be self-describing AND carry a
stable ``role=<token>`` so the Coordinator can recruit by exact match rather
than fuzzy prose. This mirrors how Codeband embeds ``role=`` tokens.

``framework`` deliberately mixes models: most specialists run on Claude, but
the Surgeon and the Safety Officer run on a different model (Codex). That is
not decoration — putting the independent safety gate on a *different* model
decorrelates blind spots, which is the core argument for cross-framework
collaboration through Band.
"""

from __future__ import annotations

from dataclasses import dataclass

from tumorboard.models import Role


@dataclass(frozen=True)
class AgentSpec:
    key: str               # config key, also AGENT_KEY for the container
    display_name: str      # Band display name + @mention handle
    role: Role             # discovery token
    framework: str         # "claude_sdk" | "codex" | "aimlapi" | "featherless" | "none"
    model: str             # exact model id passed to the adapter
    prompt_file: str       # system prompt under prompts/
    description: str       # Band description shown to peers (<= 500 chars)
    runnable: bool = True   # False = registered but never runs an LLM (e.g. referrer)


# Resolved against config at build time; see config.ModelConfig for overrides.
# Anthropic models kept here for reference / easy switch-back if you top up Claude.
_CLAUDE = "claude-opus-4-8"
_CLAUDE_FAST = "claude-sonnet-4-6"
# OpenAI (Codex) — kept as fallback reference only; Surgeon now uses aimlapi.
_CODEX = "gpt-5.5"
# AI/ML API model ids — three tiers so the board isn't one model in every seat:
_AIML_FLAGSHIP = "gpt-4.1"              # coordinator + pathologist: strongest reasoning
_AIML_STRONG   = "claude-sonnet-4-5"   # surgeon: strong Claude via AI/ML API
_AIML_LIGHT    = "qwen3-32b"            # radiologist + oncologist: fast, cheap reads
# Featherless open-weight model — the independent Safety Officer.
_FEATHERLESS_MODEL = "Qwen/Qwen3-235B-A22B"

_BAND_DESCRIPTION_MAX = 500

ROSTER: tuple[AgentSpec, ...] = (
    AgentSpec(
        key="coordinator",
        display_name="Coordinator",
        role=Role.COORDINATOR,
        framework="aimlapi",
        model=_AIML_FLAGSHIP,      # gpt-4.1 — strongest reasoning for orchestration
        prompt_file="coordinator.md",
        description=(
            "Tumor Board Coordinator — chairs the virtual MDT. Structures the "
            "referred case into a shared Case Brief, discovers and invites the "
            "relevant specialists, sequences the deliberation, collects each "
            "specialist's structured opinion, drives reconciliation of "
            "disagreements, requests the Safety Officer's gate, then compiles a "
            "recommendation WITH recorded dissent for human sign-off. Does not "
            "give clinical opinions itself. Discovery: role=mdt_coordinator"
        ),
        runnable=False,  # Script handles all orchestration; running the Coordinator
                         # as an agent causes it to reply to specialists (creating loops)
    ),
    AgentSpec(
        key="radiologist",
        display_name="Radiologist",
        role=Role.RADIOLOGY,
        framework="aimlapi",
        model=_AIML_FLAGSHIP,      # gpt-4.1 — qwen3-32b doesn't produce opinion blocks reliably
        prompt_file="radiologist.md",
        description=(
            "MDT Radiologist — interprets imaging, proposes clinical (c)TNM "
            "staging, identifies measurable disease and metastatic spread, and "
            "specifies additional imaging needed. Contributes a structured "
            "opinion and flags disagreement with pathology/surgery where the "
            "imaging diverges. Discovery: role=radiology_specialist"
        ),
    ),
    AgentSpec(
        key="pathologist",
        display_name="Pathologist",
        role=Role.PATHOLOGY,
        framework="claude_sdk",
        model=_CLAUDE_FAST,         # claude-sonnet-4-6 — cross-framework with PydanticAI + Codex
        prompt_file="pathologist.md",
        description=(
            "MDT Pathologist — interprets histology and biomarker/molecular "
            "results, assigns grade and subtype, and states which markers are "
            "decision-relevant for systemic therapy. Flags when tissue is "
            "insufficient. Contributes a structured opinion. "
            "Discovery: role=pathology_specialist"
        ),
    ),
    AgentSpec(
        key="oncologist",
        display_name="MedicalOncologist",
        role=Role.MEDICAL_ONCOLOGY,
        framework="aimlapi",
        model=_AIML_LIGHT,
        prompt_file="medical_oncologist.md",
        description=(
            "MDT Medical Oncologist — proposes systemic therapy options "
            "(chemo/targeted/immunotherapy) with guideline references and "
            "sequencing relative to surgery/radiation. Reconciles its plan with "
            "pathology biomarkers and the Surgeon's resectability read. "
            "Discovery: role=medical_oncology_specialist"
        ),
    ),
    AgentSpec(
        key="surgeon",
        display_name="Surgeon",
        role=Role.SURGERY,
        framework="aimlapi",
        model=_AIML_FLAGSHIP,          # gpt-4.1 — claude-sonnet via AIML generates bad tool names
        prompt_file="surgeon.md",
        description=(
            "MDT Surgeon — assesses resectability and operative options, weighs "
            "performance status and comorbidities against surgical risk, and "
            "states neoadjuvant vs upfront-surgery preference. Runs on a "
            "different model from the other specialists by design. "
            "Discovery: role=surgical_specialist"
        ),
    ),
    AgentSpec(
        key="safety",
        display_name="SafetyOfficer",
        role=Role.SAFETY,
        framework="codex",
        model="gpt-4.1",            # OpenAI direct — cross-framework with PydanticAI agents
        prompt_file="safety_officer.md",
        description=(
            "MDT Safety & Guidelines Officer — independent gate that screens the "
            "draft consensus for contraindications, drug interactions, missing "
            "critical data, and guideline conflicts. Can issue ESCALATE to BLOCK "
            "autonomous consensus and force human review (separation of duties). "
            "Never proposes treatment. Discovery: role=safety_officer"
        ),
    ),
    AgentSpec(
        key="referrer",
        display_name="ReferringClinician",
        role=Role.REFERRER,
        framework="none",           # never runs an LLM — REST-only proxy
        model="",
        prompt_file="",
        description=(
            "Referring clinician proxy — opens the tumor board room and submits "
            "the case to the Coordinator on behalf of a human clinician, then "
            "stays silent. Used by `tb case` to start a deliberation via the "
            "Agent API (no Enterprise Human API required). Discovery: role=referrer"
        ),
        runnable=False,
    ),
)

ROSTER_BY_KEY: dict[str, AgentSpec] = {a.key: a for a in ROSTER}
ROSTER_BY_ROLE: dict[Role, AgentSpec] = {a.role: a for a in ROSTER}


def validate_roster() -> None:
    """Fail fast on over-long descriptions (Band rejects > 500 chars)."""
    for spec in ROSTER:
        if len(spec.description) > _BAND_DESCRIPTION_MAX:
            raise ValueError(
                f"{spec.display_name} description is {len(spec.description)} "
                f"chars (> {_BAND_DESCRIPTION_MAX}). Trim it in roster.py."
            )


validate_roster()
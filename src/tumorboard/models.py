"""Structured context schemas shared across the tumor board.

These are the *contracts* that travel through Band. Every agent reads a
``CaseBrief`` from the room and writes back one of the typed opinion blocks
below. Keeping the payloads strict (Pydantic) is what makes the collaboration
auditable: a recommendation can always be traced to the structured opinions
that produced it, not just free-form chat.

NOTHING in here makes an autonomous clinical decision. The board produces a
*recommendation with recorded dissent*; a human clinician is the final
sign-off (see ``BoardRecommendation.human_signoff``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ─── enums ──────────────────────────────────────────────────────────────────


class Phase(str, Enum):
    """Deliberation phases — the board's task state, tracked in the room."""

    INTAKE = "intake"                 # Coordinator structures the case
    SPECIALIST_REVIEW = "review"      # each specialist posts an opinion
    CROSS_DISCUSSION = "discussion"   # specialists reconcile disagreements
    SAFETY_GATE = "safety_gate"       # Safety Officer screens / may block
    CONSENSUS = "consensus"           # Coordinator compiles recommendation
    HUMAN_SIGNOFF = "human_signoff"   # clinician reviews + signs (or returns)


class Confidence(str, Enum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"


class SafetyVerdictType(str, Enum):
    CLEAR = "clear"                   # no blocking concerns
    NEEDS_INFO = "needs_info"         # missing data; pause for the human/team
    ESCALATE = "escalate"            # block consensus; mandatory human review


class Role(str, Enum):
    """Discovery tokens. These match the ``role=`` strings embedded in each
    agent's Band description, so peers can be looked up by exact token."""

    COORDINATOR = "mdt_coordinator"
    RADIOLOGY = "radiology_specialist"
    PATHOLOGY = "pathology_specialist"
    MEDICAL_ONCOLOGY = "medical_oncology_specialist"
    SURGERY = "surgical_specialist"
    SAFETY = "safety_officer"
    REFERRER = "referrer"


# ─── case intake ────────────────────────────────────────────────────────────


class CaseBrief(BaseModel):
    """The structured case the whole board reasons over. Built by intake from
    a raw (synthetic) case file and posted once into the room as shared context.
    """

    case_id: str
    title: str
    demographics: str = Field(description="Age band + sex, e.g. '68F'. No names/PHI.")
    presentation: str = Field(description="Chief complaint and relevant history.")
    primary_site: str
    imaging: str = Field(default="", description="Radiology report text.")
    pathology: str = Field(default="", description="Histology / biomarker results.")
    labs: str = Field(default="", description="Relevant labs.")
    comorbidities: list[str] = Field(default_factory=list)
    performance_status: Optional[str] = Field(
        default=None, description="e.g. ECOG 0-4."
    )
    prior_treatment: str = Field(default="")
    specific_questions: list[str] = Field(
        default_factory=list,
        description="What the referring clinician wants the board to answer.",
    )
    created_at: str = Field(default_factory=_now)


# ─── specialist outputs ─────────────────────────────────────────────────────


class SpecialistOpinion(BaseModel):
    """One specialist's structured contribution. Posted into the room verbatim
    (as a fenced JSON block) so every other agent — and the auditor — can read
    it without re-parsing prose."""

    role: Role
    author: str = Field(description="Band display name of the authoring agent.")
    summary: str = Field(description="1-3 sentence headline read.")
    findings: list[str] = Field(default_factory=list)
    staging_or_grade: Optional[str] = Field(
        default=None, description="e.g. cTNM, histologic grade, molecular subtype."
    )
    recommendations: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(
        default_factory=list, description="What this specialist needs but lacks."
    )
    disagreements: list[str] = Field(
        default_factory=list,
        description="Explicit points where this specialist diverges from peers.",
    )
    confidence: Confidence = Confidence.MODERATE
    created_at: Optional[str] = Field(default_factory=_now)


class SafetyVerdict(BaseModel):
    """The Safety / Guidelines Officer's independent gate. ``ESCALATE`` blocks
    autonomous consensus and forces the case to a human — this is the
    separation-of-duties mechanic: the agents that assess cannot self-approve."""

    verdict: SafetyVerdictType
    author: str
    rationale: str
    red_flags: list[str] = Field(
        default_factory=list,
        description="Can't-miss issues: contraindications, interactions, "
        "guideline conflicts, missing critical data.",
    )
    required_before_proceeding: list[str] = Field(default_factory=list)
    created_at: Optional[str] = Field(default_factory=_now)

    @property
    def blocks_consensus(self) -> bool:
        return self.verdict == SafetyVerdictType.ESCALATE


# ─── board output ───────────────────────────────────────────────────────────


class BoardRecommendation(BaseModel):
    """The compiled output. Always carries dissent and a human sign-off slot —
    the system never closes a case on its own."""

    case_id: str
    consensus_recommendation: str
    supporting_opinions: list[Role] = Field(default_factory=list)
    recorded_dissent: list[str] = Field(
        default_factory=list,
        description="Minority positions preserved verbatim, never dropped.",
    )
    safety_verdict: SafetyVerdictType
    open_questions: list[str] = Field(default_factory=list)
    requires_human_review: bool = True
    human_signoff: Optional[str] = Field(
        default=None, description="Filled only when a clinician approves."
    )
    created_at: Optional[str] = Field(default_factory=_now)
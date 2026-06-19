"""Tests that run without a Band connection — they exercise the schemas, the
wire protocol, and the roster, which is where most logic bugs would hide."""

from __future__ import annotations

from tumorboard.models import (
    BoardRecommendation,
    CaseBrief,
    Confidence,
    Role,
    SafetyVerdict,
    SafetyVerdictType,
    SpecialistOpinion,
)
from tumorboard.protocol import (
    extract_all_opinions,
    extract_block,
    extract_phase,
    format_block,
    format_phase,
)
from tumorboard.models import Phase
from tumorboard.roster import ROSTER, ROSTER_BY_ROLE, validate_roster


def test_roster_has_full_board():
    # >= 3 agents required by the brief; we ship 6 with the mandatory roles.
    assert len(ROSTER) >= 3
    for role in (Role.COORDINATOR, Role.SAFETY, Role.RADIOLOGY, Role.PATHOLOGY):
        assert role in ROSTER_BY_ROLE


def test_roster_descriptions_within_band_limit():
    validate_roster()  # raises if any description > 500 chars


def test_cross_framework_mix():
    frameworks = {a.framework for a in ROSTER if a.runnable}
    # Both partner providers must be in use (AI/ML API + Featherless prizes).
    assert "aimlapi" in frameworks and "featherless" in frameworks
    # Span multiple real frameworks (originality / decorrelated blind spots).
    assert len({f for f in frameworks if f != "none"}) >= 3


def test_provider_config_defaults():
    from tumorboard.config import TumorBoardConfig

    cfg = TumorBoardConfig()
    aiml = cfg.provider_for("aimlapi")
    feather = cfg.provider_for("featherless")
    assert aiml and aiml.base_url == "https://api.aimlapi.com/v1"
    assert feather and feather.base_url == "https://api.featherless.ai/v1"
    assert cfg.provider_for("claude_sdk") is None  # native adapter, no base_url


def test_opinion_block_round_trip():
    op = SpecialistOpinion(
        role=Role.RADIOLOGY,
        author="Radiologist",
        summary="4cm RUL mass with hilar/subcarinal nodes.",
        findings=["spiculated RUL mass"],
        staging_or_grade="cT2aN2M0",
        recommendations=["PET-CT and brain MRI before staging is final"],
        missing_data=["PET-CT"],
        disagreements=[],
        confidence=Confidence.MODERATE,
    )
    msg = f"Here is my read.\n\n{format_block(op)}\n\nOver to you."
    parsed = extract_block(msg, SpecialistOpinion)
    assert parsed is not None
    assert parsed.role == Role.RADIOLOGY
    assert parsed.staging_or_grade == "cT2aN2M0"


def test_extract_all_opinions_collects_multiple():
    a = SpecialistOpinion(role=Role.RADIOLOGY, author="Radiologist", summary="a")
    b = SpecialistOpinion(role=Role.PATHOLOGY, author="Pathologist", summary="b")
    blob = f"{format_block(a)}\n\nsome chatter\n\n{format_block(b)}"
    found = extract_all_opinions(blob)
    assert {o.role for o in found} == {Role.RADIOLOGY, Role.PATHOLOGY}


def test_safety_escalate_blocks_consensus():
    v = SafetyVerdict(
        verdict=SafetyVerdictType.ESCALATE,
        author="SafetyOfficer",
        rationale="Molecular panel pending; first-line choice is undetermined.",
        red_flags=["Committing to systemic therapy before EGFR/ALK result"],
    )
    assert v.blocks_consensus is True
    parsed = extract_block(format_block(v), SafetyVerdict)
    assert parsed is not None and parsed.blocks_consensus


def test_phase_round_trip():
    assert extract_phase(format_phase(Phase.SAFETY_GATE)) == Phase.SAFETY_GATE


def test_recommendation_defaults_require_human():
    rec = BoardRecommendation(
        case_id="TB-2024-001",
        consensus_recommendation="Definitive chemoradiation; re-discuss after molecular result.",
        safety_verdict=SafetyVerdictType.NEEDS_INFO,
    )
    assert rec.requires_human_review is True
    assert rec.human_signoff is None


def test_case_brief_loads_from_json(tmp_path):
    import json

    data = {
        "case_id": "X1",
        "title": "t",
        "demographics": "60M",
        "presentation": "p",
        "primary_site": "lung",
        "specific_questions": ["resectable?"],
    }
    p = tmp_path / "c.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    cb = CaseBrief.model_validate_json(p.read_text(encoding="utf-8"))
    assert cb.case_id == "X1" and cb.specific_questions == ["resectable?"]
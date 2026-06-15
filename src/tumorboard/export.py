"""Export a room into an auditable Tumor Board Note.

Pulls the full conversation from Band's Agent API and renders a
clinician-readable Markdown note with structured blocks and transcript.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tumorboard.config import AgentConfigFile, TumorBoardConfig
from tumorboard.models import (
    BoardRecommendation,
    CaseBrief,
    SafetyVerdict,
    SpecialistOpinion,
)
from tumorboard.orchestration.kickoff import ROOM_FILE
from tumorboard.protocol import (
    extract_all_opinions,
    extract_block,
    extract_latest_phase,
)


def _content(msg: Any) -> str:
    return getattr(msg, "content", "") or ""


def _sender(msg: Any) -> str:
    # Handle both context API (flat) and messages API (nested) formats
    s = getattr(msg, "sender", None)
    if isinstance(s, dict):
        return s.get("name", "unknown")
    for attr in ("sender_name", "author_name"):
        v = getattr(msg, attr, None)
        if v:
            return str(v)
    return "unknown"


def _msg_type(msg: Any) -> str:
    return getattr(msg, "message_type", "text") or "text"


def _ts(msg: Any) -> str:
    for attr in ("inserted_at", "created_at", "timestamp"):
        v = getattr(msg, attr, None)
        if v:
            return str(v)[:19].replace("T", " ")
    return ""


# Strip Band mention markup: @[[uuid]] -> empty
_MENTION_RE = re.compile(r"@\[\[[0-9a-f-]+\]\]")

# Patterns that indicate a scaffold/kickoff message (not clinical content)
_SCAFFOLD_PATTERNS = [
    "HOW TO REPLY",
    "Your reply MUST include this block",
    "Use role token:",
    "Call `band_send_message`",
    "Do NOT mention any other agent",
    "send follow-up messages",
    "provide your safety verdict",
    "Summary for safety review",
]


def _is_scaffold(content: str) -> bool:
    """Check if a message is a scaffold/kickoff template (not clinical content)."""
    return any(p in content for p in _SCAFFOLD_PATTERNS)


def _is_coordinator_scaffold(sender: str, content: str) -> bool:
    """Coordinator messages that are kickoff prompts or safety requests."""
    if sender != "Coordinator":
        return False
    return _is_scaffold(content)


async def fetch_transcript(config: TumorBoardConfig, project_dir: Path) -> list[Any]:
    import httpx

    room_id = (project_dir / ROOM_FILE).read_text(encoding="utf-8").strip()
    agent_config = AgentConfigFile.load(project_dir)
    creds = agent_config.get("coordinator")

    class _Msg:
        def __init__(self, d: dict[str, Any]):
            self.__dict__.update(d)

    async with httpx.AsyncClient(timeout=30.0) as http:
        # Try both context and messages APIs to get the most complete picture.
        # Context API returns band_send_message messages; messages API returns all.
        messages_by_id: dict[str, dict] = {}

        # 1. Context API
        try:
            r = await http.get(
                f"{config.band.rest_url}/api/v1/agent/chats/{room_id}/context",
                headers={"x-api-key": creds.api_key},
            )
            r.raise_for_status()
            for m in r.json().get("data", []):
                mid = m.get("id", "")
                if mid:
                    messages_by_id[mid] = m
        except Exception:
            pass

        # 2. Messages API (may include events not in context)
        try:
            r = await http.get(
                f"{config.band.rest_url}/api/v1/agent/chats/{room_id}/messages",
                params={"status": "all", "page_size": 200},
                headers={"x-api-key": creds.api_key},
            )
            r.raise_for_status()
            for m in r.json().get("data", []):
                mid = m.get("id", "")
                if mid and mid not in messages_by_id:
                    messages_by_id[mid] = m
        except Exception:
            pass

    # Sort by inserted_at
    all_msgs = sorted(
        messages_by_id.values(),
        key=lambda m: m.get("inserted_at", ""),
    )
    return [_Msg(m) for m in all_msgs]


def render_note(messages: list[Any]) -> str:
    # Extract structured blocks from each message individually to avoid
    # unclosed ``` blocks in one message consuming closing ``` of another.
    msg_texts = []
    for m in messages:
        t = _content(m).replace("\\n", "\n")
        msg_texts.append(t)

    full_text = "\n\n".join(msg_texts)

    # Extract blocks per-message to avoid cross-message regex interference
    case: CaseBrief | None = None
    safety: SafetyVerdict | None = None
    rec: BoardRecommendation | None = None
    all_opinions: list[SpecialistOpinion] = []
    seen_roles: set[str] = set()

    for t in msg_texts:
        if not case:
            case = extract_block(t, CaseBrief)
        if not safety:
            safety = extract_block(t, SafetyVerdict)
        if not rec:
            rec = extract_block(t, BoardRecommendation)
        for op in extract_all_opinions(t):
            if op.role.value not in seen_roles:
                seen_roles.add(op.role.value)
                all_opinions.append(op)

    opinions = all_opinions
    phase = extract_latest_phase(full_text)

    lines: list[str] = ["# Tumor Board Note", ""]

    # --- Case summary ---
    if case:
        lines += [
            f"**Case:** {case.title} (`{case.case_id}`)",
            f"**Patient:** {case.demographics} — {case.primary_site}",
            f"**Presentation:** {case.presentation}",
            "",
            "**Referring questions:**",
            *[f"- {q}" for q in case.specific_questions],
            "",
        ]

    # --- Structured opinions (if parseable) ---
    if opinions:
        lines += ["## Specialist Opinions", ""]
        for op in opinions:
            lines += [
                f"### {op.role.value} — {op.author} (confidence: {op.confidence.value})",
                f"{op.summary}",
            ]
            if op.staging_or_grade:
                lines.append(f"- **Staging/grade:** {op.staging_or_grade}")
            for r in op.recommendations:
                lines.append(f"- Rec: {r}")
            for d in op.disagreements:
                lines.append(f"- Disagreement: {d}")
            for md in op.missing_data:
                lines.append(f"- Needs: {md}")
            lines.append("")

    # --- Safety gate ---
    lines += ["## Safety & Guidelines Gate", ""]
    if safety:
        lines += [
            f"**Verdict:** `{safety.verdict.value}` — {safety.rationale}",
            *[f"- Red flag: {f}" for f in safety.red_flags],
            *[f"- Required first: {r}" for r in safety.required_before_proceeding],
            "",
        ]
    else:
        lines += ["_No structured safety verdict recorded._", ""]

    # --- Recommendation ---
    lines += ["## Board Recommendation", ""]
    if rec:
        lines += [
            rec.consensus_recommendation,
            "",
            "**Recorded dissent:**",
            *([f"- {d}" for d in rec.recorded_dissent] or ["- (none)"]),
            "",
            "**Open questions:**",
            *([f"- {q}" for q in rec.open_questions] or ["- (none)"]),
            "",
            f"**Requires human review:** {rec.requires_human_review}",
            f"**Human sign-off:** {rec.human_signoff or 'PENDING — clinician must sign'}",
            "",
        ]
    else:
        lines += ["_No structured consensus recorded._", ""]

    # --- Deliberation transcript (filtered) ---
    lines += ["## Deliberation Transcript", ""]
    for msg in messages:
        sender = _sender(msg)
        mtype = _msg_type(msg)
        content = _content(msg)
        ts = _ts(msg)

        # Skip all Coordinator messages — the script handles orchestration,
        # and any Coordinator chat messages are scaffold or acknowledgment noise.
        # Also skip nudge responses (bare JSON blocks sent after a nudge request).
        if sender == "Coordinator":
            continue
        if "MISSING the required tumorboard:" in content:
            continue

        # Skip COMPILE NOW trigger from SafetyOfficer
        if sender == "SafetyOfficer" and "COMPILE NOW" in content:
            continue

        # Skip error messages (noise from model issues)
        if mtype == "error":
            continue

        # Skip task events that contain structured blocks already shown above
        if mtype == "task" and ("tumorboard:recommendation" in content
                                or "tumorboard:phase" in content):
            continue

        # Clean up mention markup
        clean = _MENTION_RE.sub("", content).strip()
        if not clean:
            continue

        # Format based on message type
        if mtype == "thought":
            lines.append(f"> *{sender} (internal note):* {clean[:500]}")
        elif mtype == "task":
            lines.append(f"> **{sender}** _{ts}_ — {clean[:500]}")
        else:
            lines.append(f"**{sender}** _{ts}_:")
            lines.append(clean[:1500])
        lines.append("")

    # --- Footer ---
    lines += [
        "---",
        f"_Final phase: {phase.value if phase else 'unknown'}._  ",
        f"_Generated {datetime.now(timezone.utc).isoformat()} from Band room transcript. "
        "This is decision-support output; a licensed clinician is responsible for "
        "the final decision._",
    ]
    return "\n".join(lines)


async def export_note(config: TumorBoardConfig, project_dir: Path, out: Path) -> Path:
    messages = await fetch_transcript(config, project_dir)
    out.write_text(render_note(messages), encoding="utf-8")
    return out

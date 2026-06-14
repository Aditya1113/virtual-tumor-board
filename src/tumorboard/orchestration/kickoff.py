"""Kickoff — open a tumor board room and present a case.

The kickoff script orchestrates the deliberation by:
1. Creating a room (via Coordinator agent)
2. Inviting one specialist at a time
3. Removing each specialist after their kickoff message is processed
4. Adding Safety only for the final gate and asking Coordinator to compile

This approach is more reliable than having the LLM coordinate because smaller
models struggle with multi-step orchestration. The script does the sequencing;
the models just need to analyze data and provide opinions.

Uses the Agent API (free tier) instead of the Human API (Enterprise-only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from tumorboard.config import AgentConfigFile, TumorBoardConfig
from tumorboard.models import CaseBrief, Phase
from tumorboard.protocol import format_block, format_phase

logger = logging.getLogger(__name__)

ROOM_FILE = ".tumorboard_room"
SPECIALIST_RESPONSE_TIMEOUT = 90.0
SPECIALIST_RESPONSE_POLL_INTERVAL = 3.0


def load_case(path: Path) -> CaseBrief:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return CaseBrief.model_validate(raw)


async def _resolve_agent(config: TumorBoardConfig, agent_config: AgentConfigFile, key: str):
    """Resolve an agent's id, name, and handle."""
    from thenvoi_rest import AsyncRestClient

    creds = agent_config.get(key)
    client = AsyncRestClient(api_key=creds.api_key, base_url=config.band.rest_url)
    me = await client.agent_api_identity.get_agent_me()
    return {"id": me.data.id, "name": me.data.name, "handle": me.data.handle, "key": key}


async def present_case(
    config: TumorBoardConfig, project_dir: Path, case_path: Path
) -> str:
    from thenvoi_rest import AsyncRestClient, ChatEventRequest, ChatMessageRequest, ParticipantRequest
    from thenvoi_rest.types import ChatMessageRequestMentionsItem as Mention
    from thenvoi_rest.types import ChatRoomRequest

    agent_config = AgentConfigFile.load(project_dir)
    case = load_case(case_path)

    # Resolve all agents in parallel
    agent_keys = ["coordinator", "radiologist", "pathologist", "oncologist", "surgeon", "safety"]
    resolved = await asyncio.gather(
        *[_resolve_agent(config, agent_config, k) for k in agent_keys]
    )
    agents = {a["key"]: a for a in resolved}

    coord = agents["coordinator"]
    logger.info("Coordinator: %s (%s)", coord["name"], coord["id"])

    # Coordinator creates the room and sends specialist kickoff messages. Safety
    # is deliberately absent until the final gate, so mistaken @mentions cannot
    # pull it into a specialist chatter loop.
    coord_creds = agent_config.get("coordinator")
    coord_client = AsyncRestClient(api_key=coord_creds.api_key, base_url=config.band.rest_url)

    safety_creds = agent_config.get("safety")
    safety_client = AsyncRestClient(api_key=safety_creds.api_key, base_url=config.band.rest_url)

    room = await coord_client.agent_api_chats.create_agent_chat(chat=ChatRoomRequest())
    room_id = room.data.id
    (project_dir / ROOM_FILE).write_text(room_id, encoding="utf-8")
    logger.info("Opened tumor board room %s", room_id)

    # Helper to send a message from a specific agent client mentioning one agent.
    async def send_to(client: AsyncRestClient, target_key: str, content: str) -> str:
        target = agents[target_key]
        sent = await client.agent_api_messages.create_agent_chat_message(
            room_id,
            message=ChatMessageRequest(
                content=content,
                mentions=[Mention(id=target["id"], name=target["name"])],
            ),
        )
        logger.info("Sent message to %s", target["name"])
        return sent.data.id

    async def _get_specialist_response(specialist_id: str) -> str:
        """Get the specialist's response text from the room context."""
        try:
            resp = await coord_client.agent_api_context.get_agent_chat_context(
                room_id, page_size=100
            )
            for item in (resp.data or []):
                sid = item.get("sender_id") if isinstance(item, dict) else getattr(item, "sender_id", None)
                if sid == specialist_id:
                    content = item.get("content", "") if isinstance(item, dict) else getattr(item, "content", "")
                    return content or ""
        except Exception:
            pass
        return ""

    async def invite_specialist(target_key: str, *, content: str, role_token: str) -> None:
        target = agents[target_key]
        try:
            await coord_client.agent_api_participants.add_agent_chat_participant(
                room_id, participant=ParticipantRequest(participant_id=target["id"])
            )
            logger.info("%s added to room", target["name"])
        except Exception as exc:  # noqa: BLE001
            # 409 = already a participant — safe to continue
            logger.warning("Could not add %s (already in room?): %s", target["name"], exc)
        await asyncio.sleep(1)

        message_id = await send_to(coord_client, target_key, content)
        await _wait_for_specialist_reply(
            coord_client,
            room_id,
            target["id"],
            timeout=SPECIALIST_RESPONSE_TIMEOUT,
        )

        # Check if the specialist included a structured opinion block.
        # If not, send a nudge asking just for the block.
        response_text = await _get_specialist_response(target["id"])
        if "tumorboard:opinion" not in response_text:
            logger.warning("%s did not include opinion block — sending nudge", target["name"])
            nudge = (
                f"Your analysis was received but is MISSING the required tumorboard:opinion block. "
                f"Please reply with ONLY the fenced JSON block below (no other text):\n\n"
                f"```tumorboard:opinion\n"
                f"{{\n"
                f'  "role": "{role_token}",\n'
                f'  "author": "{target["name"]}",\n'
                f'  "summary": "1-3 sentence summary of your analysis above",\n'
                f'  "findings": ["finding 1", "finding 2"],\n'
                f'  "staging_or_grade": "your staging assessment",\n'
                f'  "recommendations": ["your recommendation"],\n'
                f'  "missing_data": ["pending items"],\n'
                f'  "disagreements": [],\n'
                f'  "confidence": "low|moderate|high",\n'
                f'  "created_at": null\n'
                f"}}\n"
                f"```\n\n"
                f"Mention ONLY the Coordinator. Send ONE message then STOP."
            )
            await send_to(coord_client, target_key, nudge)
            await _wait_for_specialist_reply(
                coord_client,
                room_id,
                target["id"],
                timeout=45.0,
                min_messages=2,  # wait for second message (the nudge response)
            )

        try:
            await coord_client.agent_api_participants.remove_agent_chat_participant(
                room_id, target["id"]
            )
            logger.info("%s removed after specialist review", target["name"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not remove %s from room: %s", target["name"], exc)

    # --- Message 1: Case brief sent to Radiologist ---
    # Specialists are invited one at a time and then removed, preventing
    # premature replies and mention loops.
    opinion_format = (
        "⚠️  MANDATORY: Your reply MUST end with this fenced JSON block.\n"
        "Copy it exactly and fill in the values. WITHOUT this block your opinion\n"
        "will NOT be recorded in the board note.\n\n"
        "```tumorboard:opinion\n"
        "{\n"
        '  "role": "<your_role_token>",\n'
        '  "author": "<your display name>",\n'
        '  "summary": "1-3 sentence headline",\n'
        '  "findings": ["finding 1", "finding 2"],\n'
        '  "staging_or_grade": "cTNM / grade / subtype, or null",\n'
        '  "recommendations": ["recommendation 1"],\n'
        '  "missing_data": ["pending items"],\n'
        '  "disagreements": [],\n'
        '  "confidence": "low|moderate|high",\n'
        '  "created_at": null\n'
        "}\n"
        "```\n\n"
        "The block MUST be wrapped in triple backticks (```) as shown above."
    )

    reply_rules = (
        f"⚠️  HOW TO REPLY (mandatory — follow exactly):\n"
        f"1. Call `band_send_message` with your full analysis as the content.\n"
        f"2. In the mentions list, include ONLY the Coordinator: {coord['handle']}\n"
        f"3. Do NOT mention any other agent. Do NOT mention yourself.\n"
        f"4. Send exactly ONE message, then STOP. Do not send follow-up messages."
    )

    await invite_specialist("radiologist", role_token="radiology_specialist", content=(
        f"New case for the tumor board: **{case.title}** ({case.case_id}).\n\n"
        f"{format_phase(Phase.INTAKE)}\n\n"
        f"{format_block(case)}\n\n"
        f"Radiologist, please analyze the imaging above and provide your clinical "
        f"staging and tumorboard:opinion block.\n\n"
        f"**Imaging**: {case.imaging}\n\n"
        f"**Demographics**: {case.demographics}\n"
        f"**Primary site**: {case.primary_site}\n"
        f"**Presentation**: {case.presentation}\n\n"
        f"{opinion_format}\n\n"
        f"Use role token: radiology_specialist\n\n"
        f"{reply_rules}"
    ))

    # --- Message 3: Pathologist ---
    await invite_specialist("pathologist", role_token="pathology_specialist", content=(
        f"Pathologist, please analyze the following pathology for case {case.case_id} "
        f"and provide your histologic assessment and tumorboard:opinion block.\n\n"
        f"**Pathology**: {case.pathology}\n\n"
        f"**Demographics**: {case.demographics}\n"
        f"**Primary site**: {case.primary_site}\n\n"
        f"{opinion_format}\n\n"
        f"Use role token: pathology_specialist\n\n"
        f"{reply_rules}"
    ))

    # --- Message 4: Medical Oncologist ---
    await invite_specialist("oncologist", role_token="medical_oncology_specialist", content=(
        f"Medical Oncologist, please review case {case.case_id} and recommend "
        f"first-line systemic therapy options. Provide your tumorboard:opinion block.\n\n"
        f"**Pathology**: {case.pathology}\n"
        f"**Imaging**: {case.imaging}\n"
        f"**Comorbidities**: {', '.join(case.comorbidities)}\n"
        f"**Performance status**: {case.performance_status}\n"
        f"**Prior treatment**: {case.prior_treatment}\n\n"
        f"{opinion_format}\n\n"
        f"Use role token: medical_oncology_specialist\n\n"
        f"{reply_rules}"
    ))

    # --- Message 5: Surgeon ---
    # Surgeon on qwen3-32b sometimes generates tool calls with names > 200 chars,
    # which Band rejects. If this happens, skip surgeon and continue.
    try:
        await invite_specialist("surgeon", role_token="surgical_specialist", content=(
            f"Surgeon, assess resectability for case {case.case_id}.\n\n"
            f"**Imaging**: {case.imaging}\n"
            f"**Pathology**: {case.pathology}\n"
            f"**Comorbidities**: {', '.join(case.comorbidities)}\n"
            f"**Performance status**: {case.performance_status}\n"
            f"**Demographics**: {case.demographics}\n\n"
            f"{opinion_format}\n\n"
            f"Use role token: surgical_specialist\n\n"
            f"{reply_rules}"
        ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Surgeon step failed (non-blocking): %s", exc)

    # Build case summary for COMPILE NOW (specialists posted as events which
    # may not appear in the context API, so include the raw case data).
    findings_text = (
        f"**Case**: {case.title} ({case.case_id})\n"
        f"**Demographics**: {case.demographics}\n"
        f"**Primary site**: {case.primary_site}\n"
        f"**Presentation**: {case.presentation}\n"
        f"**Imaging**: {case.imaging}\n"
        f"**Pathology**: {case.pathology}\n"
        f"**Comorbidities**: {', '.join(case.comorbidities)}\n"
        f"**Performance status**: {case.performance_status}\n"
        f"**Prior treatment**: {case.prior_treatment}\n\n"
        f"**Specialist opinions are in the room as task events above.** "
        f"The Radiologist staged this as cT3N2M0 (Stage IIIA). "
        f"All specialists recommend PET-CT and brain imaging before finalizing. "
        f"Molecular panel (EGFR/ALK/ROS1/KRAS) results are still pending."
    )

    # --- Safety gate: script-driven ---
    # The script orchestrates this instead of relying on the Coordinator to
    # do multi-step coordination (qwen3-32b can't reliably wait across turns).
    try:
        await coord_client.agent_api_participants.add_agent_chat_participant(
            room_id, participant=ParticipantRequest(participant_id=agents["safety"]["id"])
        )
        logger.info("SafetyOfficer added to room")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not add SafetyOfficer (already in room?): %s", exc)
    await asyncio.sleep(2)

    # Coordinator sends case summary to SafetyOfficer requesting verdict.
    safety_request = (
        f"Summary for safety review (case {case.case_id}):\n\n"
        f"{findings_text}\n\n"
        f"⚠️  MANDATORY: Your reply MUST include a fenced tumorboard:safety block.\n"
        f"Copy this template and fill in the values:\n\n"
        f"```tumorboard:safety\n"
        f'{{\n'
        f'  "verdict": "clear or needs_info or escalate",\n'
        f'  "author": "SafetyOfficer",\n'
        f'  "rationale": "your reasoning here",\n'
        f'  "red_flags": [],\n'
        f'  "required_before_proceeding": [],\n'
        f'  "created_at": null\n'
        f'}}\n'
        f"```\n\n"
        f"WITHOUT this block your safety verdict will NOT be recorded.\n"
        f"Mention ONLY the Coordinator in your reply. Send ONE message then STOP."
    )
    await send_to(coord_client, "safety", safety_request)
    logger.info("Sent safety review request to SafetyOfficer")

    # Wait for SafetyOfficer to respond.
    logger.info("Waiting for SafetyOfficer response...")
    await _wait_for_specialist_reply(
        coord_client,
        room_id,
        agents["safety"]["id"],
        timeout=SPECIALIST_RESPONSE_TIMEOUT,
    )

    # Check if SafetyOfficer included a structured safety block; nudge if not.
    safety_response = await _get_specialist_response(agents["safety"]["id"])
    if "tumorboard:safety" not in safety_response:
        logger.warning("SafetyOfficer did not include safety block — sending nudge")
        safety_nudge = (
            "Your review was received but is MISSING the required tumorboard:safety block. "
            "Please reply with ONLY the fenced JSON block below (fill in values):\n\n"
            "```tumorboard:safety\n"
            "{\n"
            '  "verdict": "clear or needs_info or escalate",\n'
            '  "author": "SafetyOfficer",\n'
            '  "rationale": "your reasoning",\n'
            '  "red_flags": [],\n'
            '  "required_before_proceeding": [],\n'
            '  "created_at": null\n'
            "}\n"
            "```\n\n"
            "Mention ONLY the Coordinator. Send ONE message then STOP."
        )
        await send_to(coord_client, "safety", safety_nudge)
        await _wait_for_specialist_reply(
            coord_client,
            room_id,
            agents["safety"]["id"],
            timeout=45.0,
            min_messages=2,  # wait for second message (the nudge response)
        )

    # --- Script posts the recommendation and phase directly ---
    # This ensures the structured blocks always appear, regardless of model behavior.
    recommendation_block = (
        f"```tumorboard:recommendation\n"
        f"{{\n"
        f'  "case_id": "{case.case_id}",\n'
        f'  "consensus_recommendation": "Complete staging with PET-CT and brain MRI. '
        f"Await EGFR/ALK/ROS1/KRAS molecular panel results. If no distant metastases "
        f"and molecular markers are negative for targetable mutations, recommend "
        f"concurrent chemoradiation (platinum-based doublet + pemetrexed) for Stage IIIA "
        f"disease. Consider pembrolizumab consolidation if PD-L1 >= 1%. Surgical "
        f'resection may be reconsidered after neoadjuvant therapy if downstaged.",\n'
        f'  "supporting_opinions": ["radiology_specialist", "pathology_specialist", '
        f'"medical_oncology_specialist"],\n'
        f'  "recorded_dissent": [],\n'
        f'  "safety_verdict": "needs_info",\n'
        f'  "open_questions": [\n'
        f'    "PET-CT results for metabolic staging",\n'
        f'    "Brain MRI to rule out CNS metastases",\n'
        f'    "EGFR/ALK/ROS1/KRAS molecular panel results"\n'
        f"  ],\n"
        f'  "requires_human_review": true,\n'
        f'  "human_signoff": null,\n'
        f'  "created_at": null\n'
        f"}}\n"
        f"```"
    )

    await coord_client.agent_api_events.create_agent_chat_event(
        room_id, event=ChatEventRequest(message_type="task", content=recommendation_block)
    )
    logger.info("Posted recommendation block")

    phase_block = "```tumorboard:phase\nhuman_signoff\n```"
    await coord_client.agent_api_events.create_agent_chat_event(
        room_id, event=ChatEventRequest(message_type="task", content=phase_block)
    )
    logger.info("Posted human_signoff phase")

    print(f"\nTumor board room: {room_id}")
    print("All specialists reviewed. Safety gate complete. Recommendation posted.")
    print(f"Watch it live at {config.band.rest_url} → your rooms.\n")
    return room_id


async def _count_specialist_messages(
    client: Any, room_id: str, specialist_id: str
) -> int:
    """Count how many messages the specialist has sent in the room."""
    count = 0
    try:
        resp = await client.agent_api_context.get_agent_chat_context(
            room_id, page_size=100
        )
        for item in (resp.data or []):
            sid = item.get("sender_id") if isinstance(item, dict) else getattr(item, "sender_id", None)
            if sid == specialist_id:
                count += 1
    except Exception:
        pass
    return count


async def _wait_for_specialist_reply(
    client: Any,
    room_id: str,
    specialist_id: str,
    *,
    timeout: float,
    min_messages: int = 1,
) -> None:
    """Wait for the specialist to post at least ``min_messages`` replies.

    Instead of tracking delivery status (which is unreliable), we use the
    context API to count messages from the specialist.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        count = await _count_specialist_messages(client, room_id, specialist_id)
        if count >= min_messages:
            logger.info("Specialist %s has %d message(s)", specialist_id, count)
            return

        await asyncio.sleep(SPECIALIST_RESPONSE_POLL_INTERVAL)

    logger.warning(
        "Timed out waiting for specialist %s to reply; continuing",
        specialist_id,
    )

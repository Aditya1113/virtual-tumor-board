"""Run a single board agent.

Each agent runs as its own process (one Docker container, or one
``tb run --agent <key>`` invocation). It connects to Band with its own
credentials and joins the deliberation through ``agent.run()`` — from there the
adapter handles incoming @mentions, calls the model with the role's system
prompt, and posts replies back into the room. Band does the routing; this file
just keeps the connection alive.

API verified against Codeband:
  from band import Agent
  Agent.create(adapter=, agent_id=, api_key=, ws_url=, rest_url=)
  await agent.run()   /   await agent.stop(timeout=)
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from tumorboard.agents import agent_spec, build_adapter_for
from tumorboard.config import AgentConfigFile, TumorBoardConfig
from tumorboard.models import Phase
from tumorboard.orchestration.kickoff import ROOM_FILE
from tumorboard.protocol import extract_phases

logger = logging.getLogger(__name__)

_RECONNECT_BASE = 5.0
_RECONNECT_MAX = 60.0
_FINAL_PHASE_POLL_INTERVAL = 10.0


def _identity_section(display_name: str, role_token: str) -> str:
    """Tell the agent who it is on Band so its @mentions resolve correctly."""
    return (
        "## Your Band Identity\n"
        f"- Display name (your @mention handle): {display_name}\n"
        f"- Discovery role token: role={role_token}\n"
        "When you @mention a teammate, use their exact display name."
    )


def _make_agent(key: str, config: TumorBoardConfig, project_dir: Path):
    from band import Agent

    spec = agent_spec(key)
    creds = AgentConfigFile.load(project_dir).get(key)
    identity = _identity_section(spec.display_name, spec.role.value)
    adapter = build_adapter_for(key, config, identity_section=identity)

    return Agent.create(
        adapter=adapter,
        agent_id=creds.agent_id,
        api_key=creds.api_key,
        ws_url=config.band.ws_url,
        rest_url=config.band.rest_url,
    )


async def run_agent(
    config: TumorBoardConfig,
    project_dir: Path,
    key: str,
    *,
    stop_on_human_signoff: bool = True,
) -> None:
    """Run one agent under an exponential-backoff reconnect loop."""
    spec = agent_spec(key)
    attempt = 0
    monitor = None
    if stop_on_human_signoff:
        monitor = asyncio.create_task(_wait_for_human_signoff(config, project_dir))

    while True:
        attempt += 1
        agent = _make_agent(key, config, project_dir)
        try:
            logger.info("%s connecting to Band…", spec.display_name)
            run_task = asyncio.create_task(agent.run())
            if monitor is None:
                await run_task
            else:
                done, _ = await asyncio.wait(
                    {run_task, monitor}, return_when=asyncio.FIRST_COMPLETED
                )
                if monitor in done:
                    logger.info(
                        "%s stopping: room reached human_signoff",
                        spec.display_name,
                    )
                    run_task.cancel()
                    await _safe_stop(agent)
                    await asyncio.gather(run_task, return_exceptions=True)
                    return
                await run_task
        except asyncio.CancelledError:
            if monitor is not None:
                monitor.cancel()
            await _safe_stop(agent)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("%s crashed (attempt %d): %s", spec.display_name, attempt, exc)
        finally:
            await _safe_stop(agent)

        delay = min(_RECONNECT_BASE * (2 ** (attempt - 1)), _RECONNECT_MAX)
        logger.info("%s reconnecting in %.1fs", spec.display_name, delay)
        await asyncio.sleep(delay)


async def _wait_for_human_signoff(
    config: TumorBoardConfig, project_dir: Path
) -> None:
    """Return once the active Band room transcript contains human_signoff.

    The monitor polls two endpoints:
    1. /context  — chat messages (coordinator prose, @mentions)
    2. /messages — all messages including task events (where the Coordinator
       posts the tumorboard:phase block via band_send_event)

    Both are needed because band_send_event task events do NOT appear in the
    context API, which only surfaces chat messages.

    The initial_room_id guard has been intentionally removed: when agents are
    started after ``tb kickoff`` has already written the room file, the guard
    would permanently skip the current room and the agents would never stop.
    """
    import httpx

    room_file = project_dir / ROOM_FILE

    agent_config = AgentConfigFile.load(project_dir)
    creds = agent_config.get("coordinator")
    last_room_id = None

    async with httpx.AsyncClient(timeout=30.0) as http:
        while True:
            await asyncio.sleep(_FINAL_PHASE_POLL_INTERVAL)

            try:
                room_id = room_file.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.debug("Could not read %s: %s", room_file, exc)
                continue

            if not room_id:
                continue
            if room_id != last_room_id:
                logger.info("Watching room %s for human_signoff", room_id)
                last_room_id = room_id

            # Collect text from both chat messages and task events so the
            # human_signoff phase block is found regardless of how it was posted.
            combined_texts: list[str] = []

            # Poll 1: context API (chat messages)
            try:
                resp = await http.get(
                    f"{config.band.rest_url}/api/v1/agent/chats/{room_id}/context",
                    headers={"x-api-key": creds.api_key},
                )
                resp.raise_for_status()
                for m in resp.json().get("data", []):
                    combined_texts.append(m.get("content") or "")
            except Exception as exc:  # noqa: BLE001
                logger.debug("context poll failed for room %s: %s", room_id, exc)

            # Poll 2: messages list (includes task events from band_send_event)
            try:
                resp2 = await http.get(
                    f"{config.band.rest_url}/api/v1/agent/chats/{room_id}/messages",
                    headers={"x-api-key": creds.api_key},
                    params={"status": "all", "page_size": 200},
                )
                resp2.raise_for_status()
                for m in resp2.json().get("data", []):
                    combined_texts.append(m.get("content") or "")
            except Exception as exc:  # noqa: BLE001
                logger.debug("messages poll failed for room %s: %s", room_id, exc)

            if not combined_texts:
                continue

            full_text = "\n\n".join(combined_texts)
            if Phase.HUMAN_SIGNOFF in extract_phases(full_text):
                return


async def _safe_stop(agent: object) -> None:
    stop = getattr(agent, "stop", None)
    if stop is None:
        return
    try:
        await stop(timeout=2.0)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("agent.stop() raised during teardown", exc_info=True)

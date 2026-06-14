"""Register the board's agents on Band.

Uses the human REST API (your ``BAND_API_KEY``) to create one Band agent per
roster entry and persist its returned ``agent_id`` + ``api_key`` to
``agent_config.yaml``. Re-running reuses agents whose persisted id still matches
the platform, and re-registers any that are missing or whose description has
drifted (descriptions power discovery, so they must stay canonical).

API surface verified against the Codeband reference implementation:
  client.human_api_agents.list_my_agents()
  client.human_api_agents.register_my_agent(agent=AgentRegisterRequest(...))
  client.human_api_agents.delete_my_agent(id, force=True)
"""

from __future__ import annotations

import logging
from pathlib import Path

from tumorboard.config import (
    AgentConfigFile,
    AgentCredentials,
    TumorBoardConfig,
    require_band_api_key,
)
from tumorboard.roster import ROSTER

logger = logging.getLogger(__name__)


async def register_all_agents(config: TumorBoardConfig, project_dir: Path) -> None:
    from thenvoi_rest import AsyncRestClient
    from thenvoi_rest.types import AgentRegisterRequest

    api_key = require_band_api_key()
    client = AsyncRestClient(api_key=api_key, base_url=config.band.rest_url)

    existing = AgentConfigFile.load(project_dir)

    try:
        resp = await client.human_api_agents.list_my_agents()
        platform = {a.name: a for a in (resp.data or [])}
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not list existing agents (%s) — registering fresh", e)
        platform = {}

    result = AgentConfigFile()
    registered = reused = 0

    for spec in ROSTER:
        creds = existing.agents.get(spec.key)
        on_platform = platform.get(spec.display_name)

        reusable = (
            on_platform is not None
            and creds is not None
            and creds.agent_id == on_platform.id
            and (on_platform.description or "") == spec.description
        )
        if reusable:
            result.agents[spec.key] = creds  # type: ignore[assignment]
            reused += 1
            logger.info("Reusing %s (%s)", spec.display_name, creds.agent_id)  # type: ignore[union-attr]
            continue

        # Drop a stale/drifted platform agent of the same name before re-creating.
        if on_platform is not None:
            try:
                await client.human_api_agents.delete_my_agent(on_platform.id, force=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("Could not delete stale %s: %s", spec.display_name, e)

        new = await client.human_api_agents.register_my_agent(
            agent=AgentRegisterRequest(name=spec.display_name, description=spec.description)
        )
        result.agents[spec.key] = AgentCredentials(
            agent_id=new.data.agent.id,
            api_key=new.data.credentials.api_key,
        )
        registered += 1
        logger.info("Registered %s (%s)", spec.display_name, new.data.agent.id)

    result.save(project_dir)
    print(
        f"{len(result.agents)} board agents ready "
        f"({reused} reused, {registered} registered)."
    )
    print(f"Credentials written to {project_dir / 'agent_config.yaml'}")

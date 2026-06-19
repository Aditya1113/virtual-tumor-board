"""Per-agent entry point for distributed deployment.

Reads ``AGENT_KEY`` from the environment and runs that single board agent.
Used by Docker containers and ``tb run --agent <key>``::

    AGENT_KEY=coordinator  python -m tumorboard.orchestration.agent_main
    AGENT_KEY=surgeon      python -m tumorboard.orchestration.agent_main
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path


def main() -> None:
    debug = os.environ.get("TUMORBOARD_DEBUG", "").lower() in ("1", "true", "yes")
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    key = os.environ.get("AGENT_KEY")
    if not key:
        print("Error: AGENT_KEY environment variable is required.", file=sys.stderr)
        sys.exit(1)

    config_path = Path(os.environ.get("TUMORBOARD_CONFIG", "tumorboard.yaml")).resolve()
    project_dir = config_path.parent

    from tumorboard.config import TumorBoardConfig
    from tumorboard.orchestration.runner import run_agent

    config = TumorBoardConfig.load(config_path)
    asyncio.run(run_agent(config, project_dir, key))


if __name__ == "__main__":
    main()

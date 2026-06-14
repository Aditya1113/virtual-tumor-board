"""``tb`` command-line interface.

    tb register                 # create the 6 board agents on Band
    tb run                      # run the whole board locally (all agents)
    tb run --agent surgeon      # run a single agent (used by Docker)
    tb case cases/case_001_nsclc.json   # present a case, start deliberation
    tb export -o board_note.md  # render the room into a Tumor Board Note
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import click
from dotenv import load_dotenv

from tumorboard.config import TumorBoardConfig, project_dir_from_config
from tumorboard.roster import ROSTER

load_dotenv()


def _config(ctx: click.Context) -> tuple[TumorBoardConfig, Path]:
    path = Path(ctx.obj["config"]).resolve()
    return TumorBoardConfig.load(path), path.parent


@click.group()
@click.option("--config", default="tumorboard.yaml", help="Path to tumorboard.yaml")
@click.option("--debug", is_flag=True, help="Verbose logging")
@click.pass_context
def cli(ctx: click.Context, config: str, debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    ctx.obj = {"config": config}


@cli.command()
@click.pass_context
def register(ctx: click.Context) -> None:
    """Register the board's agents on Band."""
    from tumorboard.orchestration.register import register_all_agents

    cfg, project = _config(ctx)
    asyncio.run(register_all_agents(cfg, project))


@cli.command()
@click.option("--agent", "agent_key", default=None, help="Run only this agent key.")
@click.pass_context
def run(ctx: click.Context, agent_key: str | None) -> None:
    """Run the board (all agents in-process) or one agent with --agent."""
    from tumorboard.orchestration.runner import run_agent

    cfg, project = _config(ctx)

    if agent_key:
        from tumorboard.agents import agent_spec

        if not agent_spec(agent_key).runnable:
            raise click.ClickException(
                f"Agent '{agent_key}' is a non-deliberating proxy and is not run "
                "as an LLM. It's used by `tb case` to start a room."
            )
        asyncio.run(run_agent(cfg, project, agent_key))
        return

    runnable = [s for s in ROSTER if s.runnable]

    async def _run_all() -> None:
        tasks = []
        for spec in runnable:
            tasks.append(asyncio.create_task(run_agent(cfg, project, spec.key)))
            await asyncio.sleep(0.75)  # gentle stagger; avoids gateway EOFs
        await asyncio.gather(*tasks)

    click.echo(f"Starting {len(runnable)} board agents… (Ctrl-C to stop)")
    try:
        asyncio.run(_run_all())
    except KeyboardInterrupt:
        click.echo("\nStopped.")


@cli.command()
@click.argument("case_file", type=click.Path(exists=True, dir_okay=False))
@click.pass_context
def case(ctx: click.Context, case_file: str) -> None:
    """Present a case to the board and start the deliberation."""
    from tumorboard.orchestration.kickoff import present_case

    cfg, project = _config(ctx)
    asyncio.run(present_case(cfg, project, Path(case_file)))


@cli.command()
@click.option("-o", "--out", default="board_note.md", help="Output path.")
@click.pass_context
def export(ctx: click.Context, out: str) -> None:
    """Render the current room into an auditable Tumor Board Note."""
    from tumorboard.export import export_note

    cfg, project = _config(ctx)
    path = asyncio.run(export_note(cfg, project, Path(out)))
    click.echo(f"Wrote {path}")


@cli.command()
def roster() -> None:
    """Print the board roster (roles, frameworks, models)."""
    for spec in ROSTER:
        click.echo(
            f"  {spec.display_name:18s} role={spec.role.value:28s} "
            f"{spec.framework}/{spec.model}"
        )


if __name__ == "__main__":
    cli()
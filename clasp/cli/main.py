"""
clasp/cli/main.py
``clasp`` Typer entry point.

Entry point is declared in ``pyproject.toml``::

    [project.scripts]
    clasp = "clasp.cli.main:app"

Subcommands
-----------
  clasp server   — Start proxy + open config UI.
  clasp claude   — Launch Claude Code through the proxy (os.execvp).
  clasp status   — One-line status line.
  clasp stop     — Graceful shutdown via SIGTERM.
  clasp reset    — Clear provider cooldowns.
  clasp init     — Interactive first-run wizard.
  clasp vault    — Manage passphrase-encrypted config backups.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Optional

import typer

app = typer.Typer(
    name="clasp",
    help=(
        "CLASP — Claude API Switching Proxy.\n\n"
        "Rate-limit-aware local proxy that lets Claude Code use free-tier\n"
        "OpenAI-compatible APIs without ever seeing a 429 error.\n\n"
        "Quick start:\n\n"
        "  clasp server    # Start proxy + open config UI\n\n"
        "  clasp claude    # Launch Claude Code through the proxy"
    ),
    invoke_without_command=True,
    no_args_is_help=True,
    add_completion=False,
)


# ---------------------------------------------------------------------------
# clasp server
# ---------------------------------------------------------------------------

@app.command("server", help="Start the CLASP proxy and open the config UI in the browser.")
def cmd_server(
    port: Annotated[
        int,
        typer.Option("--port", "-p", help="Proxy port.", envvar="CLASP_PORT"),
    ] = 8082,
    host: Annotated[
        str,
        typer.Option("--host", help="Bind address."),
    ] = "127.0.0.1",
    no_browser: Annotated[
        bool,
        typer.Option("--no-browser", help="Start server without opening the browser."),
    ] = False,
    live: Annotated[
        bool,
        typer.Option("--live", help="Show rich TUI live panel (Sprint 6)."),
    ] = False,
    config: Annotated[
        Optional[Path],
        typer.Option(
            "--config",
            "-c",
            help="Path to config.yaml.",
            envvar="CLASP_CONFIG_PATH",
            exists=False,
            file_okay=True,
            dir_okay=False,
        ),
    ] = None,
    debug: Annotated[
        bool,
        typer.Option("--debug", help="Enable debug logging."),
    ] = False,
) -> None:
    from clasp.cli.cmd_server import run

    run(
        port=port,
        host=host,
        no_browser=no_browser,
        live=live,
        config=config,
        debug=debug,
    )


# ---------------------------------------------------------------------------
# clasp claude
# ---------------------------------------------------------------------------

@app.command(
    "claude",
    help="Launch Claude Code connected to the CLASP proxy.",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def cmd_claude(
    ctx: typer.Context,
    auto_start: Annotated[
        bool,
        typer.Option(
            "--auto-start",
            help="Auto-start the CLASP server if it is not running.",
            hidden=True,
        ),
    ] = False,
) -> None:
    """
    Launch Claude Code through the CLASP proxy.

    All extra arguments are forwarded unchanged to the ``claude`` binary::

      clasp claude --resume abc123def456
      clasp claude --continue
      clasp claude --print "fix this bug"
      clasp claude --dangerously-skip-permissions
    """
    from clasp.cli.cmd_claude import run

    run(passthrough_args=list(ctx.args), auto_start=auto_start)


# ---------------------------------------------------------------------------
# clasp status
# ---------------------------------------------------------------------------

@app.command("status", help="Print one-line proxy status.")
def cmd_status(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON."),
    ] = False,
) -> None:
    from clasp.cli.cmd_status import status_cmd

    status_cmd(as_json=json_output)


# ---------------------------------------------------------------------------
# clasp stop
# ---------------------------------------------------------------------------

@app.command("stop", help="Gracefully stop the running CLASP server.")
def cmd_stop() -> None:
    from clasp.cli.cmd_stop import stop_cmd

    stop_cmd()


# ---------------------------------------------------------------------------
# clasp reset
# ---------------------------------------------------------------------------

@app.command("reset", help="Reset provider cooldown state.")
def cmd_reset(
    provider: Annotated[
        Optional[str],
        typer.Argument(help="Provider to reset (omit to reset all)."),
    ] = None,
) -> None:
    from clasp.cli.cmd_reset import reset_cmd

    reset_cmd(provider=provider)


# ---------------------------------------------------------------------------
# clasp init
# ---------------------------------------------------------------------------

@app.command("init", help="Interactive first-run setup wizard.")
def cmd_init() -> None:
    from clasp.cli.cmd_init import init_cmd

    init_cmd()


# ---------------------------------------------------------------------------
# clasp vault
# ---------------------------------------------------------------------------

from clasp.cli.cmd_vault import vault_app  # noqa: E402

app.add_typer(vault_app, name="vault")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app()
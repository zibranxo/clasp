"""
tests/unit/test_cli_commands.py
===============================
Verify CLI subcommands are wired to real handlers (not Sprint 6 stubs)
and that `clasp vault` subcommands exist and respond cleanly.
"""

from __future__ import annotations

from unittest.mock import patch

from typer.testing import CliRunner

from clasp.cli.main import app

runner = CliRunner()


def test_cli_help_lists_all_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("server", "claude", "status", "stop", "reset", "init", "vault"):
        assert cmd in result.output


def test_cli_status_dispatches_to_status_cmd():
    with patch("clasp.cli.cmd_status.status_cmd") as mock_cmd:
        result = runner.invoke(app, ["status", "--json"])
    assert result.exit_code == 0
    mock_cmd.assert_called_once_with(as_json=True)


def test_cli_stop_dispatches_to_stop_cmd():
    with patch("clasp.cli.cmd_stop.stop_cmd") as mock_cmd:
        result = runner.invoke(app, ["stop"])
    assert result.exit_code == 0
    mock_cmd.assert_called_once_with()


def test_cli_reset_dispatches_to_reset_cmd():
    with patch("clasp.cli.cmd_reset.reset_cmd") as mock_cmd:
        result = runner.invoke(app, ["reset", "nvidia_nim"])
    assert result.exit_code == 0
    mock_cmd.assert_called_once_with(provider="nvidia_nim")


def test_cli_init_dispatches_to_init_cmd():
    with patch("clasp.cli.cmd_init.init_cmd") as mock_cmd:
        result = runner.invoke(app, ["init"])
    assert result.exit_code == 0
    mock_cmd.assert_called_once_with()


def test_cli_vault_status_when_missing(tmp_path):
    missing = tmp_path / "vault.json"
    result = runner.invoke(app, ["vault", "status", "--vault", str(missing)])
    assert result.exit_code == 0
    assert "not enabled" in result.output

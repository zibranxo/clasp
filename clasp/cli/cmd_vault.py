"""
clasp/cli/cmd_vault.py
======================
`clasp vault` subcommands for managing a passphrase-protected encrypted backup
of `~/.clasp/config.yaml` using PBKDF2-HMAC-SHA256 (100,000 iterations) and
AES-256-GCM.

Requires the optional ``vault`` extra: ``uv sync --extra vault``.

Backup JSON format (compatible with the browser vault export schema):
  {
    "version": "1.0",
    "timestamp": <unix ms>,
    "salt": [<16 bytes>],
    "encryptedConfig": {
      "data": [<ciphertext + 16-byte GCM tag>],
      "iv": [<12 bytes>],
      "timestamp": <unix ms>
    }
  }
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Annotated

import typer

vault_app = typer.Typer(
    name="vault",
    help="Manage passphrase-encrypted configuration backups (~/.clasp/vault.json).",
    no_args_is_help=True,
)

DEFAULT_CONFIG_PATH = Path.home() / ".clasp" / "config.yaml"
DEFAULT_VAULT_PATH = Path.home() / ".clasp" / "vault.json"
PBKDF2_ITERATIONS = 100_000
SALT_BYTES = 16
IV_BYTES = 12


def _require_crypto():
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError as exc:
        typer.echo(
            "Vault encryption requires the optional 'vault' extra.\n"
            "Install with: uv sync --extra vault",
            err=True,
        )
        raise typer.Exit(1) from exc
    return AESGCM, PBKDF2HMAC, hashes


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    _, PBKDF2HMAC, hashes = _require_crypto()
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def _zero_buffer(buf: bytearray) -> None:
    """Best-effort overwrite of a mutable byte buffer (Python strings remain GC-managed)."""
    for i in range(len(buf)):
        buf[i] = 0


def encrypt_payload(plaintext: bytes, passphrase: str) -> dict:
    """Encrypt *plaintext* into the CLASP vault JSON structure."""
    AESGCM, _, _ = _require_crypto()
    salt = os.urandom(SALT_BYTES)
    iv = os.urandom(IV_BYTES)
    key_buf = bytearray(_derive_key(passphrase, salt))
    plain_buf = bytearray(plaintext)
    try:
        ciphertext = AESGCM(bytes(key_buf)).encrypt(iv, bytes(plain_buf), None)
    finally:
        _zero_buffer(key_buf)
        _zero_buffer(plain_buf)
    now_ms = int(time.time() * 1000)
    return {
        "version": "1.0",
        "timestamp": now_ms,
        "salt": list(salt),
        "encryptedConfig": {
            "data": list(ciphertext),
            "iv": list(iv),
            "timestamp": now_ms,
        },
    }


def decrypt_payload(envelope: dict, passphrase: str) -> bytes:
    """Decrypt a CLASP vault JSON envelope back to plaintext bytes."""
    AESGCM, _, _ = _require_crypto()
    salt = bytes(envelope["salt"])
    enc = envelope["encryptedConfig"]
    iv = bytes(enc["iv"])
    data = bytes(enc["data"])
    key_buf = bytearray(_derive_key(passphrase, salt))
    try:
        return AESGCM(bytes(key_buf)).decrypt(iv, data, None)
    finally:
        _zero_buffer(key_buf)


def _prompt_passphrase(confirm: bool = False) -> str:
    pw = typer.prompt("Vault passphrase", hide_input=True, confirmation_prompt=confirm)
    if confirm and len(pw) < 8:
        typer.echo("Passphrase must be at least 8 characters.", err=True)
        raise typer.Exit(1)
    return pw


@vault_app.command("status", help="Show whether an encrypted vault file exists.")
def vault_status(
    vault_path: Annotated[Path, typer.Option("--vault", help="Vault file path.")] = DEFAULT_VAULT_PATH,
) -> None:
    if not vault_path.exists():
        typer.echo(f"Vault: not enabled ({vault_path} does not exist).")
        return
    try:
        envelope = json.loads(vault_path.read_text(encoding="utf-8"))
        version = envelope.get("version", "unknown")
        ts = envelope.get("timestamp", "unknown")
        typer.echo(f"Vault: enabled | path={vault_path} | version={version} | updated_ms={ts}")
    except Exception as exc:
        typer.echo(f"Vault: file unreadable ({exc})", err=True)
        raise typer.Exit(1) from exc


@vault_app.command("enable", help="Encrypt ~/.clasp/config.yaml into ~/.clasp/vault.json.")
def vault_enable(
    config_path: Annotated[Path, typer.Option("--config", help="Config YAML path.")] = DEFAULT_CONFIG_PATH,
    vault_path: Annotated[Path, typer.Option("--vault", help="Output vault path.")] = DEFAULT_VAULT_PATH,
) -> None:
    if not config_path.exists():
        typer.echo(f"Config file not found: {config_path}", err=True)
        raise typer.Exit(1)
    passphrase = _prompt_passphrase(confirm=True)
    envelope = encrypt_payload(config_path.read_bytes(), passphrase)
    vault_path.parent.mkdir(parents=True, exist_ok=True)
    vault_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    typer.echo(f"Vault enabled: encrypted {config_path} -> {vault_path}")


@vault_app.command("export", help="Export an encrypted backup JSON from ~/.clasp/config.yaml.")
def vault_export(
    output: Annotated[Path, typer.Argument(help="Destination backup JSON path.")],
    config_path: Annotated[Path, typer.Option("--config", help="Config YAML path.")] = DEFAULT_CONFIG_PATH,
) -> None:
    if not config_path.exists():
        typer.echo(f"Config file not found: {config_path}", err=True)
        raise typer.Exit(1)
    passphrase = _prompt_passphrase(confirm=True)
    envelope = encrypt_payload(config_path.read_bytes(), passphrase)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
    typer.echo(f"Exported encrypted backup to {output}")


@vault_app.command("import", help="Decrypt an encrypted backup JSON and restore config.yaml.")
def vault_import(
    backup: Annotated[Path, typer.Argument(help="Encrypted backup JSON path.")],
    config_path: Annotated[Path, typer.Option("--config", help="Destination config YAML path.")] = DEFAULT_CONFIG_PATH,
) -> None:
    if not backup.exists():
        typer.echo(f"Backup file not found: {backup}", err=True)
        raise typer.Exit(1)
    passphrase = _prompt_passphrase(confirm=False)
    try:
        envelope = json.loads(backup.read_text(encoding="utf-8"))
        plaintext = decrypt_payload(envelope, passphrase)
    except Exception as exc:
        typer.echo(f"Failed to decrypt backup (wrong passphrase or corrupt file): {exc}", err=True)
        raise typer.Exit(1) from exc
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_bytes(plaintext)
    typer.echo(f"Restored configuration to {config_path}")


@vault_app.command("disable", help="Decrypt vault.json back to config.yaml and remove the vault file.")
def vault_disable(
    vault_path: Annotated[Path, typer.Option("--vault", help="Vault file path.")] = DEFAULT_VAULT_PATH,
    config_path: Annotated[Path, typer.Option("--config", help="Destination config YAML path.")] = DEFAULT_CONFIG_PATH,
) -> None:
    if not vault_path.exists():
        typer.echo(f"Vault is not enabled ({vault_path} does not exist).")
        return
    passphrase = _prompt_passphrase(confirm=False)
    try:
        envelope = json.loads(vault_path.read_text(encoding="utf-8"))
        plaintext = decrypt_payload(envelope, passphrase)
    except Exception as exc:
        typer.echo(f"Failed to decrypt vault (wrong passphrase or corrupt file): {exc}", err=True)
        raise typer.Exit(1) from exc
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_bytes(plaintext)
    vault_path.unlink(missing_ok=True)
    typer.echo(f"Vault disabled: restored {config_path} and removed {vault_path}")

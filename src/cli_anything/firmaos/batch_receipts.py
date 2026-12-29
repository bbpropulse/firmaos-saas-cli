"""Private, atomic progress snapshots. Save receipts, never input files or credentials."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import click

from .auth_store import AuthError, _private_directory
from .terminal.hosted_mcp_access import private_output, private_temporary


def _new_receipt(ctx, param, path):
    if path is not None and (
        path == Path("-") or path.exists() or path.is_symlink() or not path.parent.is_dir()
    ):
        raise click.BadParameter("Escolha um arquivo novo em uma pasta existente.")
    return path


receipt_option = click.option(
    "--recibo",
    callback=_new_receipt,
    type=click.Path(path_type=Path, dir_okay=False),
    help="Arquivo JSON privado novo. Por padrão, usa a pasta de recibos do CLI.",
)


def receipt_directory() -> Path:
    config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    root = Path(os.getenv("FIRMAOS_CLI_HOME") or config / "firmaos-saas-cli")
    if not root.is_absolute():
        raise click.UsageError("Informe o caminho absoluto da pasta FIRMAOS_CLI_HOME.")
    directory = root / "recibos"
    _private_directory(directory)
    return directory


def _default_path() -> Path:
    return receipt_directory() / f"{uuid4()}.json"


def _save(path, report):
    # Write in the same directory so an interrupt always leaves the previous
    # complete JSON file or its complete replacement, never a truncated receipt.
    try:
        with private_temporary(path.parent) as (tmp, stream):
            stream.write(json.dumps(report, ensure_ascii=False, allow_nan=False).encode())
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(tmp, path)
    except (OSError, ValueError) as exc:
        raise click.ClickException(
            "Falha ao atualizar o recibo. Confira a última posição antes de retomar."
        ) from exc


@contextmanager
def journal(
    mcp, report, destination, *, migration_connection: Literal["required", "optional"] | None = None
):
    """Open before the first write and publish progress even on a remote error."""
    office = mcp.call("consultar_escritorio_atual", {})
    try:
        office_id = str(UUID(str(office["escritorio_id"])))
    except (ValueError, TypeError, KeyError) as exc:
        raise click.ClickException("Não foi possível identificar o escritório da conexão.") from exc

    if report.get("office_id", office_id) != office_id:
        raise click.ClickException("O escritório do manifesto não corresponde à conexão atual.")
    report["office_id"] = office_id
    # Direct history also works when chat approvals (and the connection ID)
    # are unavailable. Retrying a refusal must always verify that ID.
    if migration_connection == "required" or (
        migration_connection == "optional" and office.get("conexao_migracao_id") is not None
    ):
        # An approver may read the checkpoint of a delegated plan, but only the
        # designated OAuth connection can execute it. This UUID survives refresh.
        try:
            connection = str(UUID(str(office["conexao_migracao_id"])))
        except (ValueError, TypeError, KeyError) as exc:
            raise click.ClickException(
                "Não foi possível identificar a conexão da migração."
            ) from exc
        if report.get("connection_id", connection) != connection or report.get(
            "executor_connection_id"
        ) not in (None, connection):
            raise click.ClickException("A conexão atual não corresponde à execução da migração.")
        report["connection_id"] = connection

    try:
        path = destination.absolute() if destination else _default_path()
        report.update(receipt_file=str(path), interrupted=False)
        with private_output(path) as stream:
            stream.write(json.dumps(report, ensure_ascii=False).encode())
    except FileExistsError as exc:
        raise click.UsageError("O recibo já existe. Escolha um arquivo novo.") from exc
    except (AuthError, OSError) as exc:
        raise click.ClickException("Não foi possível criar um recibo privado.") from exc

    def save():
        _save(path, report)

    try:
        yield save
        save()
    except (Exception, KeyboardInterrupt):
        report["interrupted"] = True
        try:
            save()
        finally:
            click.get_current_context().find_root().obj["emit"](report)
        raise

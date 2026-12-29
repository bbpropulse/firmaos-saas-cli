"""Manage personal MCP credentials using the native session for each audience."""

from __future__ import annotations

import re
from http.client import HTTPException
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import click

from .core.mcp import Failure, safe_message
from .native_session import read_session
from .terminal import hosted_mcp_access as access

_ORIGIN = access._DEFAULT_ORIGIN
_PREFIX = {"escritorio": "fmos_mcp_", **access._TOKEN_PREFIX}
_FILE = click.Path(path_type=Path, dir_okay=False)
_ALIASES = {"equipe": "escritorio", "central": "plataforma"}


class _Target(NamedTuple):
    role: str
    path: str
    endpoint: str
    office_id: UUID | None

    def request(self, session, method, *, body=None, identifier=None):
        path = self.path if identifier is None else f"{self.path}/{identifier}"
        try:
            return access.request_api(
                _ORIGIN, path, session, method, body, office_id=self.office_id
            )
        except (ValueError, OSError, HTTPException) as exc:
            status = re.search(r"\(HTTP (\d{3})\)", str(exc))
            if status:
                code = status[1]
                raise Failure(
                    f"A API recusou a operação (HTTP {code}). Confira a sessão e as permissões.",
                    3 if code in {"401", "403"} else 4,
                ) from None
            raise Failure(
                "Não foi possível confirmar a resposta. Liste as conexões antes de repetir.", 5
            ) from None


def _target(papel: str, escritorio: str | None) -> _Target:
    role = _ALIASES.get(papel, papel)
    if role == "escritorio":
        try:
            office_id = UUID(escritorio or "")
        except ValueError:
            raise click.UsageError("Informe o UUID em --escritorio para a equipe.") from None
        return _Target(role, "/api/v1/office/hosted-mcp-connections", _ORIGIN + "/mcp", office_id)
    if role == "portal" and not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", escritorio or ""):
        raise click.UsageError("Informe a subpasta do Portal em --escritorio.")
    try:
        path, endpoint = access.role_paths(role, escritorio)
    except ValueError:
        raise click.UsageError(
            "Use --escritorio com uma subpasta de 3 a 48 caracteres no Portal. "
            "A Central não usa --escritorio."
        ) from None
    return _Target(role, path, _ORIGIN + endpoint, None)


def _public(value) -> dict:
    try:
        data = access.public_connection(value)
    except ValueError:
        raise Failure("O servidor não confirmou o identificador da conexão.", 5) from None
    # Never print nested payloads, credentials or terminal escapes from a label.
    return {
        k: safe_message(v).replace("\n", " ") if isinstance(v, str) else v
        for k, v in data.items()
        if v is None or isinstance(v, (str, bool))
    }


def _scope(fn):
    fn = click.option(
        "--escritorio", help="UUID no escritório, subpasta no Portal. Omita na Central."
    )(fn)
    fn = click.option("--sessao", required=True, type=_FILE, help="Sessão de 'api entrar'.")(fn)
    return click.argument("papel", type=click.Choice([*_PREFIX, *_ALIASES]))(fn)


@click.group("conexoes")
def connections():
    """Gerencie suas conexões MCP com a sessão pessoal da aplicação."""


@connections.command("listar")
@_scope
@click.pass_obj
def list_connections(obj, papel, sessao, escritorio):
    """Liste as próprias conexões sem expor credenciais."""
    target = _target(papel, escritorio)
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True, "acao": "listar", "endpoint": target.endpoint})
    data = target.request(read_session(sessao), "GET")
    records = data.get("connections")
    if not isinstance(records, list):
        raise Failure("O servidor não retornou a lista de conexões.", 5)
    obj["emit"](
        {
            "endpoint": target.endpoint,
            "disponivel": data.get("available", True) is True,
            "conexoes": [_public(row) for row in records],
        }
    )


@connections.command("emitir")
@_scope
@click.option("--saida", required=True, type=_FILE, help="Novo arquivo privado da credencial.")
@click.option("--nome", required=True, help="Nome para reconhecer a conexão.")
@click.option("--escrita", is_flag=True, help="Solicite escrita na Central ou no Portal.")
@click.option("--confirmar", is_flag=True)
@click.pass_obj
def issue(obj, papel, sessao, escritorio, saida, nome, escrita, confirmar):
    """Emita uma conexão pessoal. Para escrever no escritório, use login OAuth."""
    target = _target(papel, escritorio)
    nome = nome.strip()
    if not (1 <= len(nome) <= 80 and nome.isprintable()) or safe_message(nome) != nome:
        raise click.UsageError("Use um nome de 1 a 80 caracteres sem controles ou credenciais.")
    if target.office_id and escrita:
        raise click.UsageError("O token pessoal do escritório é de leitura. Use 'firmaos login'.")
    if obj["dry_run"]:
        if saida.exists() or saida.is_symlink() or not saida.parent.is_dir():
            raise click.UsageError("Escolha um arquivo novo em --saida.")
        return obj["emit"](
            {
                "simulacao": True,
                "acao": "emitir",
                "endpoint": target.endpoint,
                "escrita": escrita,
                "confirmar": confirmar,
                "exige_confirmacao": True,
            }
        )
    if not confirmar:
        raise click.UsageError("Use --confirmar para emitir uma credencial.")
    session = read_session(sessao)
    body = {"label": nome}
    if not target.office_id:
        body["allow_write"] = escrita
    identifier = None
    try:
        # Reserve before issuance. The official helper uses O_EXCL and 0600,
        # syncs the bytes and removes incomplete files on exceptions.
        with access.private_output(saida) as handle:
            result = target.request(session, "POST", body=body)
            public = _public(result.get("connection", result))
            identifier = UUID(public["id"])
            token = result.get("token")
            if (
                not isinstance(token, str)
                or not re.fullmatch(_PREFIX[target.role] + r"[A-Za-z0-9_-]{43}", token)
                or result.get("endpoint", target.endpoint) != target.endpoint
                or public.get("revoked_at") is not None
                or public.get("allow_write", False) is not escrita
            ):
                raise Failure(
                    "O servidor não confirmou uma credencial válida do perfil escolhido.", 5
                )
            handle.write((token + "\n").encode("ascii"))
    except BaseException:
        # The API shows a token only once. Avoid occupying an active slot if
        # credential validation, write, flush, fsync or close failed.
        if identifier is not None:
            try:
                target.request(session, "DELETE", identifier=identifier)
            except Failure:
                raise Failure(
                    f"Confira a conexão {identifier}. A revogação não pôde ser confirmada.", 5
                ) from None
        raise
    obj["emit"](
        {
            "endpoint": target.endpoint,
            "arquivo_da_credencial": str(saida),
            "conexao": public,
        }
    )


@connections.command("revogar")
@_scope
@click.option("--conexao", required=True, type=click.UUID, help="UUID da conexão escolhida.")
@click.option("--confirmar", is_flag=True)
@click.pass_obj
def revoke(obj, papel, sessao, escritorio, conexao, confirmar):
    """Revogue somente a conexão pessoal identificada pelo UUID."""
    target = _target(papel, escritorio)
    result = {"endpoint": target.endpoint, "conexao": str(conexao)}
    if obj["dry_run"]:
        return obj["emit"](
            {
                "simulacao": True,
                "acao": "revogar",
                "confirmar": confirmar,
                "exige_confirmacao": True,
                **result,
            }
        )
    if not confirmar:
        raise click.UsageError("Use --confirmar para revogar a conexão selecionada.")
    target.request(read_session(sessao), "DELETE", identifier=conexao)
    obj["emit"]({"conexao_revogada": str(conexao), "endpoint": target.endpoint})


def register(group: click.Group) -> None:
    group.add_command(connections)

"""Local expiry checks and explicit reauthentication for native UI sessions."""

import os
import re
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import click

from .core.mcp import Failure
from .terminal import entrar_firmaos as terminal
from .terminal import hosted_mcp_access as access

_FILE = click.Path(path_type=Path, dir_okay=False)
_RENEW = "Use 'firmaos api renovar equipe --sessao ARQUIVO' ou 'portal' com --escritorio SLUG."


def _load(path: Path):
    # These claims are only used to reject expired files locally. The API
    # authenticates every request and is authoritative for all permissions.
    try:
        token = access.read_session(path)
        claims = terminal._claims(token)
        exp = claims.get("exp")
        if type(exp) is not int or not 0 < exp < 253402300800:
            raise ValueError
    except (ValueError, OSError, RecursionError):
        raise Failure(
            "Use um arquivo de sessão pessoal válido e privado (0600) gerado por 'api entrar'.",
            3,
        ) from None
    return token, claims


def read_session(path: Path) -> str:
    token, claims = _load(path)
    if claims["exp"] <= time.time() + 30:
        raise Failure(f"Sessão vencida ou prestes a vencer. {_RENEW}", 3)
    return token


@click.command("sessao")
@click.option("--sessao", required=True, type=_FILE)
@click.pass_obj
def status(obj, sessao):
    """Confira a validade local sem exibir a sessão nem consultar o servidor."""
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True, "validacao": "A sessão não foi lida."})
    _, claims = _load(sessao)
    remaining = claims["exp"] - time.time()
    obj["emit"](
        {
            "expira_em": datetime.fromtimestamp(claims["exp"], UTC).isoformat(),
            "segundos_restantes": max(0, int(remaining)),
            "renovar": remaining <= 30,
            "orientacao": _RENEW if remaining <= 30 else None,
            "validacao": "Validade local. Permissões e revogação dependem do servidor.",
        }
    )


@click.command("renovar")
@click.argument("papel", type=click.Choice(["equipe", "portal"]))
@click.option("--sessao", required=True, type=_FILE)
@click.option("--escritorio", help="Endereço do escritório no Portal.")
@click.option("--fator-totp", type=click.UUID)
@click.pass_obj
def renew(obj, papel, sessao, escritorio, fator_totp):
    """Refaça o login da mesma conta e substitua a sessão. Nenhuma operação é repetida."""
    if papel == "portal" and not re.fullmatch("[a-z0-9-]{3,48}", escritorio or ""):
        raise click.UsageError("O Portal exige --escritorio SLUG.")
    if papel != "portal" and escritorio:
        raise click.UsageError("Indique o endereço do escritório somente para o Portal.")
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True, "papel": papel, "exige_login": True})
    if not sys.stdin.isatty():
        raise click.UsageError("O login nativo exige terminal interativo.")
    original, previous = _load(sessao)
    if not previous.get("sub") or sessao.is_symlink():
        raise Failure("Não foi possível identificar a sessão. Use 'api entrar' em arquivo novo.", 3)
    # The official login stores only an access token. Never copy passwords,
    # refresh grants or the user's previous command into the session file.
    with tempfile.TemporaryDirectory(prefix=".firmaos-", dir=sessao.parent) as directory:
        new = Path(directory) / "sessao"
        terminal.login(
            SimpleNamespace(
                perfil=papel,
                auth=terminal._AUTH,
                api=terminal._API,
                app=terminal._APP,
                chave_publica=None,
                escritorio=escritorio,
                fator_totp=fator_totp,
                aceitar_convite=False,
                retomar_ativacao=False,
                saida=new,
            )
        )
        current = terminal._claims(read_session(new))
        if any(previous.get(key) != current.get(key) for key in ("sub", "iss")):
            raise Failure("A conta mudou. A sessão anterior foi preservada.", 3)
        if sessao.is_symlink() or _load(sessao)[0] != original:
            raise Failure(
                "O arquivo de sessão foi alterado durante o login. Confira 'api sessao'.", 3
            )
        os.replace(new, sessao)
    obj["emit"](
        {
            "perfil": papel,
            "arquivo_sessao": str(sessao),
            "expira_em": datetime.fromtimestamp(current["exp"], UTC).isoformat(),
            "renovada": True,
        }
    )

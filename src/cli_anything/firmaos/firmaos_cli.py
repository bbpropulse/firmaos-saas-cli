"""Command-line interface to FirmaOS SaaS."""

from __future__ import annotations

import json
import os
import shlex
import sys
from contextvars import ContextVar
from pathlib import Path

import click
import httpx

from . import (
    __version__,
    batches,
    connections,
    exports,
    files,
    history_upload,
    native,
    private,
    tools,
    web,
)
from .auth import SCOPES, Auth, AuthError, _discovery
from .core.mcp import Failure, McpClient, safe_message
from .core.parameters import emit, preview


@click.group(invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="firmaos-saas-cli")
@click.option(
    "--perfil",
    "profile",
    envvar="FIRMAOS_PERFIL",
    default="default",
    show_default=True,
    help="Nome da sessão OAuth local. Cada nome autoriza um escritório.",
)
@click.option(
    "--credencial-mcp",
    type=click.Path(path_type=Path, dir_okay=False),
    help="Arquivo pessoal 0600 do MCP de Portal, Central ou escritório.",
)
@click.option("--json", "machine", is_flag=True, help="Saída JSON para scripts.")
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    help="Simule sem acessar o servidor, abrir o navegador ou salvar alterações.",
)
@click.option(
    "--timeout", type=click.IntRange(1, 1800), default=180, help="Tempo limite do MCP em segundos."
)
@click.pass_context
def cli(ctx, profile, credencial_mcp, machine, dry_run, timeout):
    """FirmaOS SaaS · trabalhe com as permissões do seu perfil.

    Comece com login e quem-sou. Use ferramentas para descobrir o catálogo
    atual e descrever NOME para conferir os parâmetros. Sem comando, abre o
    terminal interativo. Use --json e --dry-run antes do comando.
    """
    client = None

    def get_client():
        nonlocal client
        if dry_run:
            raise click.UsageError(
                "Esta consulta é online. Remova --dry-run para consultar o servidor."
            )
        if client is None:
            auth = native.Personal(credencial_mcp) if credencial_mcp else Auth(profile)
            client = McpClient(auth, timeout=timeout)
            ctx.call_on_close(client.close)
        return client

    def oauth():
        if credencial_mcp:
            raise click.UsageError("A sessão OAuth usa --perfil. Remova --credencial-mcp.")
        return Auth(profile)

    ctx.obj = {
        "json": machine,
        "profile": profile,
        "dry_run": dry_run,
        "client": get_client,
        "oauth": oauth,
        "emit": lambda value: emit(preview(value) if dry_run else value, machine=machine),
        "timeout": timeout,
        "credential": credencial_mcp,
    }
    if not ctx.invoked_subcommand:
        ctx.invoke(repl)


@cli.command()
@click.option("--modo", type=click.Choice(list(SCOPES)), default="perfil", show_default=True)
@click.option(
    "--sem-navegador", is_flag=True, help="Mostra o endereço para abrir no navegador desta máquina."
)
@click.option("--espera", type=click.IntRange(15, 600), default=300)
@click.pass_obj
def login(obj, modo, sem_navegador, espera):
    """Entre pelo navegador. Escolha a conta, o escritório e o nível de acesso."""
    auth = obj["oauth"]()
    if obj["dry_run"]:
        return obj["emit"](
            {
                "simulacao": True,
                "perfil": auth.profile,
                "modo": modo,
                "escopos": SCOPES[modo].split(),
            }
        )
    if modo == "perfil":
        click.echo(
            "Confira o escritório no navegador e escolha “Operar com as permissões do meu perfil”.",
            err=True,
        )
    info = auth.login(
        modo,
        timeout=espera,
        open_browser=not sem_navegador,
        show_url=lambda url: click.echo(url, err=True),
    )
    if info.get("mode") != modo:
        click.echo(
            "A autorização concedida é mais restrita. Veja os escopos em firmaos status.", err=True
        )
    obj["emit"](info)


@cli.command()
@click.pass_obj
def status(obj):
    """Confirme o estado local da sessão OAuth sem imprimir credenciais."""
    obj["emit"](obj["oauth"]().status())


@cli.command()
@click.pass_obj
def logout(obj):
    """Esqueça o acesso local. A revogação remota fica nas conexões da conta."""
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True, "perfil": obj["profile"]})
    result = obj["oauth"]().logout()
    obj["emit"]({**result, "revogacao_remota": "https://app.firmaos.com.br/app/conexoes-mcp"})


@cli.command()
@click.pass_obj
def diagnostico(obj):
    """Confira a saúde e a descoberta OAuth públicas. Não inicia uma autorização."""
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True})
    auth = obj["oauth"]()
    with auth._client() as client:
        _discovery(client, auth.issuer, auth.endpoint, SCOPES["perfil"])
        health = client.get("health/mcp")
        health.raise_for_status()
        payload = health.json()
        if not isinstance(payload, dict) or payload.get("status") != "healthy":
            raise Failure("O MCP não confirmou a disponibilidade.", 5)
    obj["emit"](
        {
            "endpoint": auth.endpoint,
            "mcp": "ok",
            "oauth": "ok",
            "pkce": "S256",
            "versao": __version__,
        }
    )


_in_repl = ContextVar("firmaos_in_repl", default=False)


def _split_line(line: str) -> list[str]:
    """Keep path separators on all systems, even for a manifest from another OS."""
    # shlex drops bare backslashes in POSIX mode, which can select a different
    # file. Keep its quoting and escaped spaces, including escaped JSON quotes.
    chars = []
    quote = None
    it = iter(enumerate(line))
    for pos, char in it:
        if char == "\\" and quote != "'":
            after = line[pos + 1 : pos + 2]
            if after and (after == '"' or (not quote and (after == "'" or after.isspace()))):
                chars.extend((char, next(it)[1]))
                continue
            chars.append(char)
        elif char in {"'", '"'}:
            if quote == char:
                quote = None
            elif not quote:
                quote = char
        chars.append(char)
    return shlex.split("".join(chars))


@cli.command()
@click.pass_obj
def repl(obj):
    """Terminal interativo. Digite ajuda ou sair. Não salva histórico em disco."""
    from .utils.repl_skin import ReplSkin

    if _in_repl.get():
        raise click.UsageError("O terminal já está aberto.")
    mark = _in_repl.set(True)
    click.get_current_context().call_on_close(lambda: _in_repl.reset(mark))
    interactive = sys.stdin.isatty() and not obj["json"]
    skin = ReplSkin(
        "firmaos",
        version=__version__,
        history_file=os.devnull,
        skill_path=str(Path(__file__).parent / "skills/SKILL.md"),
    )
    if interactive:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.history import InMemoryHistory

        session = PromptSession(history=InMemoryHistory())
        skin.section("FirmaOS SaaS • " + __version__)
        skin.info("Digite ajuda para conferir os comandos ou sair para encerrar.")
    base = ["--perfil", obj["profile"], "--timeout", str(obj["timeout"])]
    if obj["credential"]:
        base += ["--credencial-mcp", str(obj["credential"])]
    if obj["json"]:
        base.append("--json")
    if obj["dry_run"]:
        base.append("--dry-run")
    failed = 0
    while True:
        try:
            line = (
                session.prompt(ANSI(skin.prompt(project_name=obj["profile"])))
                if interactive
                else input()
            )
        except EOFError:
            break
        except KeyboardInterrupt:
            if not interactive:
                raise
            continue
        try:
            parts = _split_line(line)
        except ValueError:
            failed = report(click.UsageError("Confira as aspas do comando."), obj["json"])
            if not interactive:
                break
            continue
        if not parts:
            continue
        if parts[0] in ("exit", "sair", "quit"):
            break
        if parts[0] in ("help", "ajuda", "?"):
            parts = parts[1:] + ["--help"]
        code = run(base + parts)
        if code:
            failed = code
            if not interactive:
                break
    if not interactive and failed:
        raise click.exceptions.Exit(failed)


for module in (tools, files, batches, web, native, private, connections, exports):
    module.register(cli)

cli.commands["historico"].add_command(history_upload.send_manifest)


def report(error, machine):
    msg = safe_message(error.format_message())
    if machine:
        click.echo(
            json.dumps({"erro": msg, "codigo": error.exit_code}, ensure_ascii=False), err=True
        )
    else:
        click.echo("Erro · " + msg, err=True)
    return error.exit_code


def run(argv):
    machine = "--json" in argv
    try:
        result = cli.main(args=argv, prog_name="firmaos", standalone_mode=False)
        return result if type(result) is int else 0
    except click.ClickException as exc:
        return report(exc, machine)
    except AuthError as exc:
        return report(Failure(str(exc), 3), machine)
    except (EOFError, click.Abort, KeyboardInterrupt):
        return report(Failure("Comando cancelado.", 130), machine)
    except FileExistsError:
        return report(Failure("O arquivo de saída já existe. Escolha um novo nome.", 2), machine)
    except (OSError, httpx.HTTPError, ValueError, RuntimeError) as exc:
        return report(
            Failure(
                "Operação não concluída. Verifique os arquivos, a conexão e o estado da solicitação. ("
                + type(exc).__name__
                + ")",
                5,
            ),
            machine,
        )


def main():
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()

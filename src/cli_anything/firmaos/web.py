"""Open a known SaaS screen without passing credentials to a browser."""

import re
import unicodedata
import webbrowser
from typing import NamedTuple
from uuid import UUID

import click

from ._web_routes import OFFICE_PREFIX, ROUTES, SLUG_LIMIT

ORIGIN = "https://app.firmaos.com.br"


class Route(NamedTuple):
    nome: str
    titulo: str
    escopo: str
    caminho: str
    detalhe: str


_CATALOG = {row[0]: Route(*row) for row in ROUTES}


def _simplify(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c)
    )


def _link(route: Route, office: str | None, record: UUID | None) -> str:
    path = route.caminho
    if record is not None:
        if not route.detalhe:
            raise click.UsageError("Este destino não aceita --id. Consulte 'web listar'.")
        path = route.detalhe.format(id=record)
    if office is not None:
        if route.escopo == "central" or route.nome == "escritorios":
            raise click.UsageError("Este destino é global. Use sem --atual ou --escritorio.")
        if not (
            isinstance(office, str)
            and 3 <= len(office) <= SLUG_LIMIT
            and re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", office)
        ):
            raise click.UsageError("Endereço de escritório inválido. Informe somente a subpasta.")
        suffix = "/portal" if route.escopo == "portal" else path.removeprefix("/app")
        path = f"{OFFICE_PREFIX}/{office}{suffix}"
    return ORIGIN + path


@click.group("web")
def web():
    """Navegue por telas que usam a sessão e as permissões do navegador."""


@web.command("listar")
@click.argument("busca", required=False, default="")
@click.option("--escopo", type=click.Choice(["escritorio", "portal", "central"]))
@click.pass_context
def list_pages(ctx: click.Context, busca: str, escopo: str | None):
    """Consulte o catálogo offline de destinos. A lista não concede acesso."""
    term = _simplify(busca)
    results = [
        r
        for r in _CATALOG.values()
        if (not escopo or r.escopo == escopo)
        and term in _simplify(f"{r.nome} {r.titulo} {r.caminho}")
    ]
    root = ctx.find_root().obj
    if root["json"]:
        root["emit"]([r._asdict() for r in results])
    elif results:
        for r in results:
            usage = r.nome + (" [--id UUID]" if r.detalhe else "")
            click.echo(f"{usage:<42} {r.titulo} ({r.escopo})")
    else:
        click.echo("Nenhum destino encontrado.")


@web.command("abrir")
@click.argument(
    "rota",
    shell_complete=lambda ctx, param, prefix: [
        name for name in _CATALOG if name.startswith(prefix)
    ],
)
@click.option("--id", "record", type=click.UUID, help="UUID do registro a abrir.")
@click.option("--escritorio", "office", metavar="SLUG", help="Subpasta do escritório.")
@click.option(
    "--atual/--offline",
    default=False,
    help="Consulte o endereço no MCP. Por padrão, usa a seleção do navegador.",
)
@click.option("--url-only", is_flag=True, help="Mostre o link sem abrir o navegador.")
@click.pass_context
def open_page(
    ctx: click.Context,
    rota: str,
    record: UUID | None,
    office: str | None,
    atual: bool,
    url_only: bool,
):
    """Abra uma tela de 'web listar', como em 'web abrir tarefas --atual'."""
    route = _CATALOG.get(rota)
    if route is None:
        raise click.UsageError("Destino desconhecido. Confira os nomes em 'web listar'.")
    root = ctx.find_root().obj
    if atual:
        if office is not None:
            raise click.UsageError("Escolha --atual ou --escritorio.")
        if root.get("dry_run"):
            raise click.UsageError(
                "A simulação é offline. Use --escritorio SLUG no lugar de --atual."
            )
        if route.escopo == "central" or route.nome == "escritorios":
            raise click.UsageError("Este destino é global. Use sem --atual.")
        data = root["client"]().call("consultar_escritorio_atual", {})
        office = data.get("endereco") if isinstance(data, dict) else None
        if not office:
            raise click.ClickException(
                "O MCP não informou o endereço. Escolha o escritório com 'web abrir escritorios'."
            )
    url = _link(route, office, record)
    url_only = url_only or bool(root.get("dry_run"))
    if not url_only:
        try:
            opened = webbrowser.open_new_tab(url)
        except (webbrowser.Error, OSError):
            opened = False
        if not opened:
            raise click.ClickException("Navegador indisponível. Repita com --url-only.")
    if root["json"]:
        root["emit"]({"url": url, "aberto": not url_only})
    else:
        click.echo(url)


def register(group: click.Group) -> None:
    group.add_command(web)

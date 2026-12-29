"""Explicit user-session access to the hosted UI contract, separate from OAuth grants."""

import re
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import click
import httpx

from . import (
    connections,
    native_downloads,
    native_invitations,
    native_originals,
    native_receipts,
    native_session,
)
from .core.contracts import local_route, validate_write
from .core.discovery import operation_rows
from .core.mcp import Failure
from .core.parameters import fields, read_json
from .core.statements import read_statement
from .native_routes import check_route, route_info
from .native_validation import (
    accepts_session_key,
    archive_preview,
    catalog,
    check_session_options,
    parse_uploads,
    profile_filters,
    session_contract,
    validate_request,
)
from .terminal import entrar_firmaos as terminal
from .terminal import hosted_mcp_access as access
from .tools import fold, invoke_alias

ORIGIN = "https://api.firmaos.com.br"
FILE = click.Path(path_type=Path, dir_okay=False)
SECRET = re.compile(
    r"(^|_)(password|secret|access_token|token|ticket|refresh_token|api_key|authorization|private_key|senha|credential|client_secret|"
    r"activation_url|invitation_url|invite_url|signed_url|private_link|private_url|"
    r"upload_url|download_url|identity_review_receipt)$",
    re.IGNORECASE,
)


def clean(value):
    if isinstance(value, dict):
        return {
            k: ("[privado]" if SECRET.search(k) and not isinstance(v, bool) else clean(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [clean(item) for item in value]
    return value


class Personal:
    """Personal token format selects a fixed, audience-specific MCP endpoint."""

    def __init__(self, path):
        self.value = access._read_private_file(path)
        for prefix, endpoint in (
            ("fmos_mcp_", "/mcp"),
            ("fmos_platform_", "/mcp/plataforma"),
            ("fmos_pmt_", "/portal/mcp"),
        ):
            if re.fullmatch(prefix + r"[a-zA-Z0-9_-]{24,256}", self.value):
                self.endpoint = ORIGIN + endpoint
                return
        raise Failure("O arquivo não contém uma credencial pessoal do MCP.", 3)

    def token(self, *, rejected=None):
        if rejected is not None:
            raise Failure("A credencial pessoal foi recusada. Confira o serviço e a validade.", 3)
        return self.value


def definition(method, path):
    key = method.upper() + " " + path
    entry = catalog()["operations"].get(key)
    if entry is None:
        raise click.UsageError(
            "Use o método e o modelo exatos de firmaos api listar. Preencha marcadores com --rota."
        )
    return entry


def _models(entry):
    models = {}

    def visit(value):
        if isinstance(value, dict):
            if "$ref" in value:
                name = value["$ref"].split("/")[-1]
                if name not in models:
                    models[name] = catalog()["schemas"][name]
                    visit(models[name])
            for part in value.values():
                visit(part)
        if isinstance(value, list):
            for item in value:
                visit(item)

    visit(entry)
    return models


def _render(template, values):
    names = set(re.findall(r"{(\w+)}", template))
    if names != set(values):
        raise click.UsageError(
            "Preencha cada marcador da rota exatamente uma vez com --rota nome=valor."
            + (" Informe " + ", ".join(sorted(names)) + "." if names else "")
        )
    for key, value in values.items():
        if not isinstance(value, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,160}", value):
            raise click.UsageError("Segmento de rota inválido.")
        template = template.replace("{" + key + "}", value)
    return template


@click.group()
def api():
    """Contratos da interface via OAuth do escritório ou sessão nativa explícita."""


@api.command("listar")
@click.argument("busca", required=False)
@click.option(
    "--metodo", type=click.Choice(["GET", "POST", "PATCH", "PUT", "DELETE"], case_sensitive=False)
)
@click.pass_obj
def list_native(obj, busca, metodo):
    """Consulte o catálogo local do SaaS. A API verifica a permissão ao executar."""
    data = []
    for key, spec in catalog()["operations"].items():
        method, path = key.split(" ", 1)
        if metodo and method != metodo.upper():
            continue
        if busca and fold(busca) not in fold(key + " " + spec.get("summary", "")):
            continue
        info = route_info(method, path)
        data.append(
            {
                "metodo": method,
                "rota": path,
                "acao": spec.get("summary", ""),
                "modalidade": info["modalidade"],
                "credencial": info["credencial"],
            }
        )
    obj["emit"](data)


@api.command("descrever")
@click.argument("metodo")
@click.argument("rota")
@click.pass_obj
def describe(obj, metodo, rota):
    """Exiba os parâmetros, o corpo e os modelos OpenAPI da interface."""
    operation = definition(metodo, rota)
    spec = session_contract(metodo.upper(), rota, operation)
    info = route_info(metodo.upper(), rota)
    profile = local_route(metodo.upper(), rota)
    if filters := profile_filters(profile):
        info["filtros_obrigatorios_mcp"] = filters
    if projected := catalog().get("mcp_operations", {}).get(f"{metodo.upper()} {rota}"):
        info["contrato_mcp"] = projected
    elif profile and operation != spec:
        info["contrato_mcp"] = operation
    if metodo.upper() != "GET" and info["generica"]:
        info["chave_na_sessao"] = (
            "Use --chave UUID para reconhecer repetições do mesmo cadastro."
            if accepts_session_key(metodo.upper(), rota)
            else "Sem --chave. Confira o identificador previsto no corpo e o resultado antes de repetir."
        )
    data = {**spec, **info}
    obj["emit"]({**data, "components": {"schemas": _models(data)}})


@api.command("entrar")
@click.argument("papel", type=click.Choice(["equipe", "portal", "titular"]))
@click.option("--saida", required=True, type=FILE)
@click.option("--escritorio", help="Endereço do escritório no Portal.")
@click.option("--aceitar-convite", is_flag=True)
@click.option("--retomar-ativacao", is_flag=True)
@click.option("--fator-totp", type=click.UUID)
@click.pass_obj
def enter(obj, papel, **options):
    """Login nativo opcional com o utilitário oficial do FirmaOS. Para OAuth use login."""
    if papel == "titular" and options["aceitar_convite"] == options["retomar_ativacao"]:
        raise click.UsageError(
            "No primeiro acesso use --aceitar-convite ou --retomar-ativacao. Titular ativo entra por api entrar equipe."
        )
    if options["retomar_ativacao"] and not (
        papel == "titular" or (papel == "equipe" and options["aceitar_convite"])
    ):
        raise click.UsageError(
            "Use --retomar-ativacao como titular ou como equipe com --aceitar-convite."
        )
    if papel == "portal" and not re.fullmatch("[a-z0-9-]{3,48}", options["escritorio"] or ""):
        raise click.UsageError("O Portal exige --escritorio SLUG.")
    if papel != "portal" and options["escritorio"]:
        raise click.UsageError("Indique o endereço do escritório somente para o Portal.")
    _destination(options["saida"])
    if obj["dry_run"]:
        return obj["emit"]({"simulacao": True, "papel": papel})
    if not sys.stdin.isatty():
        raise click.UsageError("O login nativo exige terminal interativo.")
    params = SimpleNamespace(
        perfil=papel,
        auth=terminal._AUTH,
        api=ORIGIN,
        app=terminal._APP,
        chave_publica=None,
        **options,
    )
    result = terminal.login(params)
    obj["emit"](result)


def _destination(path):
    if path and (path.exists() or path.is_symlink() or not path.parent.is_dir()):
        raise click.UsageError("Escolha um arquivo novo em --saida dentro de uma pasta existente.")


def _mcp_spec(obj, method, modelo, escritorio):
    if obj["dry_run"]:
        spec = local_route(method, modelo)
        if not spec:
            raise click.UsageError(
                "Rota ausente do catálogo MCP local. Consulte 'api descrever' para a modalidade e credencial."
            )
        return spec
    client = obj["client"]()
    if escritorio and client.call("consultar_escritorio_atual", {}).get("escritorio_id") != str(
        escritorio
    ):
        raise Failure(
            "O escritório selecionado difere do perfil OAuth. Confira firmaos quem-sou.", 3
        )
    available = operation_rows(client.call("processa_list_capabilities", {}), for_api=True)
    matches = [op for op in available if op.get("method") == method and op.get("path") == modelo]
    if len(matches) != 1:
        raise Failure(
            "Não há contrato MCP único para esta conexão e rota. Confira firmaos operacoes e as permissões do perfil.",
            3,
        )
    return matches[0]


@api.command("executar")
@click.argument("metodo")
@click.argument("modelo")
@click.option("--sessao", type=FILE, help="Arquivo particular gerado por api entrar.")
@click.option("--escritorio", type=click.UUID, help="UUID de escritório para X-Office-ID.")
@click.option("--rota", multiple=True, help="Marcador do caminho, por exemplo task_id=UUID.")
@click.option("--filtro", multiple=True, help="Consulta HTTP em campo=valor.")
@click.option("--corpo", help="JSON, @arquivo ou - para stdin.")
@click.option("--form", multiple=True, help="Campos de formulário, nome=valor.")
@click.option("--arquivo", multiple=True, help="Parte multipart em nome=caminho.")
@click.option(
    "--chave",
    help="Chave MCP. Com --sessao, UUID apenas ao criar tarefa, compromisso, contato ou oportunidade.",
)
@click.option("--aprovacao", help="Identificador da aprovação concedida pelo MCP.")
@click.option("--preparar", is_flag=True, help="Solicite a prévia de uma operação do MCP.")
@click.option(
    "--saida",
    type=FILE,
    help="Salve a resposta em arquivo privado novo. Em convites, salve só o link validado.",
)
@click.option("--confirmar", is_flag=True)
@click.pass_obj
def execute(
    obj,
    metodo,
    modelo,
    sessao,
    escritorio,
    rota,
    filtro,
    corpo,
    form,
    arquivo,
    chave,
    aprovacao,
    preparar,
    saida,
    confirmar,
):
    """Use o OAuth do MCP ou a API da interface com --sessao.

    Para extratos use --arquivo file=CAMINHO. Para outros envios, consulte
    ged enviar, historico enviar ou transferir.
    """
    method = metodo.upper()
    operation = definition(method, modelo)
    if sessao:
        operation = session_contract(method, modelo, operation)
    check_route(method, modelo, sessao, saida, arquivo)
    route_fields = fields(rota)
    path = _render(modelo, route_fields)
    if sessao and (preparar or aprovacao is not None):
        raise click.UsageError(
            "A prévia e aprovação do MCP exigem a conexão OAuth. Retire --sessao."
        )
    if sessao and obj.get("credential"):
        raise click.UsageError("Escolha apenas a sessão nativa ou a credencial MCP.")
    if corpo is not None and (form or arquivo):
        raise click.UsageError("Escolha JSON ou formulário.")
    if method == "GET" and (corpo is not None or form or arquivo):
        raise click.UsageError("Consultas GET usam --filtro.")
    if not sessao and (arquivo or saida or form):
        raise click.UsageError("Para arquivos use ged ou a sessão nativa com --sessao.")
    if sessao:
        if method == "GET" and (confirmar or chave is not None):
            raise click.UsageError("Consultas GET dispensam --confirmar e --chave.")
        if (
            path.startswith("/api/v1/office/")
            and not path.startswith("/api/v1/office/hosted-workspaces")
            or path.startswith("/api/v1/dashboard/")
        ) and not escritorio:
            raise click.UsageError(
                "Indique --escritorio UUID. Para listar, use GET /api/v1/office/hosted-workspaces."
            )
        if chave is not None and not re.fullmatch(r"[!-~]{1,256}", chave):
            raise click.UsageError("Indique uma chave HTTP sem espaços ou controles.")
    params = fields(filtro)
    if method == "GET" and modelo == native_downloads.AUDIT:
        native_downloads.audit_options(params, saida)
    _destination(saida)
    uploads = parse_uploads(arquivo)
    body = read_json(corpo)
    if (
        body != clean(body)
        and corpo != "-"
        and (not corpo.startswith("@") or not access.is_private_file(Path(corpo[1:])))
    ):
        raise click.UsageError("Envie segredos por stdin ou em arquivo com permissão 0600.")
    form_data = fields(form)
    if form_data != clean(form_data) or params != clean(params):
        raise click.UsageError("Não informe segredos na URL ou nos campos do terminal.")
    profile = None if sessao else local_route(method, modelo)
    validate_request(
        operation,
        route_fields,
        params,
        body,
        has_json=corpo is not None,
        session=sessao is not None,
        form=form_data,
        files=[name for name, _ in uploads],
        profile=profile,
    )
    if sessao:
        check_session_options(method, modelo, operation, params, body, chave)
    if sessao and method != "GET" and not (confirmar or obj["dry_run"]):
        raise click.UsageError("Confira o corpo e informe --confirmar.")
    if uploads:
        # Both multipart contracts in this edition are statement uploads. The
        # schema check above requires a single part named "file".
        name, source = uploads[0]
        content, media = read_statement(source, form_data.get("format"), mcp=False)
    invitation = method == "POST" and modelo in native_invitations.LINKS
    if invitation:
        native_invitations.check_ticket(modelo, body)
    if not sessao:
        if profile:
            validate_write(profile, chave, aprovacao, preparar, confirmar, dry_run=obj["dry_run"])
        spec = _mcp_spec(obj, method, modelo, escritorio)

        def report(result):
            if obj["dry_run"]:
                result = dict(
                    clean(result),
                    via="mcp",
                    metodo=method,
                    caminho=path,
                    confirmar=confirmar,
                    preparar=preparar,
                    escrita=spec["mutating"],
                    exige_confirmacao=spec["mutating"] and not preparar,
                    **archive_preview(method, operation, params),
                )
            obj["emit"](result)

        return invoke_alias(
            {**obj, "emit": report},
            spec.get("alias") or spec["operation_id"],
            route_fields,
            params,
            body,
            chave,
            aprovacao,
            preparar,
            confirmar,
            spec=spec,
        )
    if obj["dry_run"]:
        writing = method != "GET"
        return obj["emit"](
            {
                "simulacao": True,
                "validacao": "Contrato OpenAPI local. Sessão, permissões e regras de negócio dependem do servidor.",
                "permissoes_verificadas": False,
                "escrita": writing,
                "confirmar": confirmar,
                "preparar": preparar,
                "exige_confirmacao": writing and not preparar,
                "aprovacao_informada": aprovacao is not None,
                "saida_privada": saida is not None,
                "via": "sessao",
                "metodo": method,
                "caminho": path,
                "filtros": list(params),
                **archive_preview(method, operation, params),
                "arquivos": len(arquivo),
                "aceita_chave": accepts_session_key(method, modelo),
                "chave_informada": chave is not None,
            }
        )
    headers = {"Authorization": "Bearer " + native_session.read_session(sessao)}
    if method == "GET" and modelo in native_originals.PORTAL_DOWNLOADS:
        headers["Accept-Encoding"] = "identity"
    if escritorio:
        headers["X-Office-ID"] = str(escritorio)
    if chave:
        headers["Idempotency-Key"] = chave
    with ExitStack() as stack:
        kwargs = {}
        if corpo is not None:
            kwargs["json"] = body
        if form_data:
            kwargs["data"] = form_data
        if uploads:
            kwargs["files"] = [(name, (source.name, content, media))]
        target = stack.enter_context(access.private_output(saida)) if saida else None
        http = stack.enter_context(
            httpx.Client(trust_env=False, follow_redirects=False, timeout=180)
        )
        if invitation:
            expected = native_invitations.review(http, ORIGIN + path, body, headers, route_fields)
        with http.stream(
            method, ORIGIN + path, params=params, headers=headers, **kwargs
        ) as response:
            if response.status_code == 401:
                raise Failure(
                    "Sessão recusada (HTTP 401). Use 'firmaos api renovar' e confira o resultado "
                    "antes de repetir. Nenhuma operação foi reenviada.",
                    3,
                )
            if response.status_code == 409:
                native_receipts.client_conflict(method, modelo, response)
            if not response.is_success:
                raise Failure(
                    f"A API da interface retornou HTTP {response.status_code}. Confira a sessão, o escritório e o contrato.",
                    3 if response.status_code in (401, 403) else 4,
                )
            if invitation:
                result = native_invitations.save_link(modelo, response, expected, target)
            elif method == "POST" and modelo == "/api/v1/office/notes":
                result = clean(native_receipts.note(response, body, target))
            elif method == "POST" and modelo in native_receipts.RECEIPTS:
                result = native_receipts.save(modelo, response, body, target)
            elif method == "GET" and modelo == native_downloads.AUDIT:
                result = native_downloads.audit_page(response, params, target)
                if target is None:
                    result = clean(result)
            elif method == "POST" and modelo == native_downloads.ARTIFACT:
                result = native_downloads.delivery_zip(response, target)
            elif method == "GET" and modelo in native_originals.PORTAL_DOWNLOADS:
                result = native_originals.portal_download(response, target)
            elif method == "GET" and modelo in (
                native_originals.DOCUMENT,
                native_originals.EVIDENCE,
            ):
                result = native_originals.original(
                    response,
                    target,
                    route_fields,
                    params,
                    evidence=modelo == native_originals.EVIDENCE,
                )
            elif method == "GET" and modelo == native_downloads.REPORT:
                result = native_downloads.report(response, target)
            elif method == "POST" and modelo == native_downloads.SALES:
                result = native_downloads.sales(response, target, body)
            elif method == "POST" and modelo == native_downloads.PIPELINE and target is not None:
                result = native_downloads.pipeline(response, target, body)
            elif method == "GET" and modelo == native_downloads.STATEMENT:
                result = native_downloads.statement(response, target)
            elif method == "GET" and modelo == native_downloads.RECEIPT:
                result = native_downloads.receipt_pdf(response, target)
            elif target is not None:
                for block in response.iter_bytes():
                    target.write(block)
                result = {}
            elif response.status_code == 204 or response.headers.get("content-length") == "0":
                result = {"status": response.status_code}
            elif "json" in response.headers.get("Content-Type", ""):
                response.read()
                result = clean(response.json())
            else:
                raise Failure(
                    "O servidor já respondeu com conteúdo binário. Confira o resultado antes de repetir. Escolha --saida para downloads."
                )
            if target is not None:
                result.update(arquivo=str(saida), bytes=target.tell())
    obj["emit"](result)


def register(group):
    api.add_command(native_session.status)
    api.add_command(native_session.renew)
    api.add_command(connections.issue, name="conectar")
    group.add_command(api)

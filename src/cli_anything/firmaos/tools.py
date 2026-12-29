"""Common Portuguese commands and access to every tool in the authorized MCP catalog."""

import re
from pathlib import Path

import click

from .core.batch_checks import check_batch_result, normalize_reason, raise_for_batch_errors
from .core.batch_conflicts import check_batch_conflict
from .core.business_rules import validate_business
from .core.contracts import (
    effective_schema,
    grouped_operation,
    local_alias,
    local_route,
    local_tool,
    simulation,
    valid_key,
    validate_inputs,
    validate_write,
)
from .core.discovery import (
    CENTRAL_PREPARE,
    central_action,
    checked_descriptor,
    describe_alias,
    direct_operations,
    fold,
    identity,
    operation_rows,
    search_direct,
)
from .core.mcp import Failure, receipt_payload, unwrap
from .core.parameters import assign, check_write, fields, read_json, writing
from .core.statements import STATEMENTS, statement_arguments
from .exports import save_pipeline
from .native_validation import catalog, validate_alias


@click.command("quem-sou")
@click.option("--bruto", is_flag=True, help="Preserva o envelope de identidade, se disponível.")
@click.pass_obj
def who(obj, bruto):
    """Mostre a identidade autorizada ou o escopo da conexão na Central."""
    if obj["dry_run"]:
        if obj.get("credential"):
            return obj["emit"](
                {
                    "simulacao": True,
                    "permissoes_verificadas": False,
                    "validacao": "A ferramenta de identidade depende do catálogo da conexão pessoal.",
                }
            )
        return obj["emit"](simulation("consultar_escritorio_atual", {}, False))
    obj["emit"](identity(obj["client"](), bruto))


@click.command("ferramentas")
@click.argument("busca", required=False)
@click.option("--tipo", type=click.Choice(["consulta", "alteracao"]))
@click.option("--completo", is_flag=True, help="Inclui os contratos e parâmetros de entrada.")
@click.pass_obj
def tools(obj, busca, tipo, completo):
    """Liste as ferramentas disponíveis para a conexão."""
    result = []
    for name, spec in obj["client"]().tools().items():
        effect = "alteracao" if writing(spec) else "consulta"
        title = spec.get("title") or (spec.get("description") or "").partition("\n")[0]
        if tipo and tipo != effect:
            continue
        if busca and fold(busca) not in fold(name.replace("_", " ") + " " + name + " " + title):
            continue
        result.append(
            spec if completo else {"ferramenta": name, "efeito": effect, "descricao": title}
        )
    obj["emit"](result)


@click.command("descrever")
@click.argument("nome")
@click.pass_obj
def describe(obj, nome):
    """Mostre o contrato de uma ferramenta, ação da Central ou alias v1.*."""
    client = obj["client"]()
    if nome.startswith("v1."):
        return obj["emit"](checked_descriptor(describe_alias(client, nome)))
    spec = central_action(client, nome) or client.describe(nome)
    if "inputSchema" in spec:
        spec = {**spec, "inputSchema": effective_schema(nome, spec["inputSchema"])}
    obj["emit"](spec)


@click.command("buscar")
@click.argument("texto")
@click.option("--dominio")
@click.option("--modo", type=click.Choice(["consulta", "alteracao", "todos"]), default="todos")
@click.option("--limite", type=click.IntRange(1, 20), default=15)
@click.option("--inicio", type=click.IntRange(0, 100_000), default=0)
@click.pass_obj
def search(obj, texto, dominio, modo, limite, inicio):
    """Localize ações por tema ou nome, com as permissões atuais."""
    if not texto.strip() or len(texto) > 120:
        raise click.UsageError("Pesquise de 1 a 120 caracteres.")
    client = obj["client"]()
    if "processa_encontrar_operacao" not in client.tools():
        return obj["emit"](search_direct(client, texto, dominio, modo, limite, inicio))
    args = {"consulta": texto, "modo": modo, "limite": limite, "inicio": inicio}
    if dominio:
        args["dominio"] = dominio
    obj["emit"](client.call("processa_encontrar_operacao", args))


@click.command("operacoes")
@click.argument("dominio", required=False)
@click.option("--tipo", type=click.Choice(["consulta", "alteracao"]))
@click.option("--em-lote", is_flag=True)
@click.option("--completo", is_flag=True)
@click.pass_obj
def operations(obj, dominio, tipo, em_lote, completo):
    """Liste operações e ferramentas disponíveis no serviço atual."""
    args = {}
    if dominio:
        args["domain"] = dominio
    if tipo:
        args["mutating"] = tipo == "alteracao"
    client = obj["client"]()
    if "processa_list_capabilities" in client.tools():
        data = operation_rows(client.call("processa_list_capabilities", args))
    elif em_lote:
        data = []
    else:
        data = direct_operations(client, dominio, tipo)
    result = []
    for row in data:
        batch = "processa_submit_batch" in row["ferramentas"]
        if em_lote and not batch:
            continue
        result.append(
            row
            if completo
            else {
                "operacao": row.get("alias") or row["operation_id"],
                **({"categoria": row["categoria"]} if "categoria" in row else {}),
                "efeito": row["efeito"],
                "lote": batch,
                "ferramentas": ", ".join(row["ferramentas"]),
            }
        )
    obj["emit"](result)


def _inputs(fn):
    for decorator in (
        click.option("--args", "args_json", help="Argumentos em JSON, @arquivo ou - para stdin."),
        click.option(
            "--campo", "-c", multiple=True, help="campo=texto ou campo:=JSON. Pode repetir."
        ),
        click.option("--dados", help="Conteúdo do campo dados. Aceita JSON, @arquivo ou -."),
        click.option(
            "--chave",
            help="Em compromissos, use o UUID de request_id. Mantenha a chave na retomada.",
        ),
        click.option(
            "--preparar",
            is_flag=True,
            help="Solicita apenas a prévia, quando o contrato permite.",
        ),
        click.option("--aprovacao", help="Identificador da aprovação já concedida."),
        click.option("--confirmar", is_flag=True, help="Autoriza enviar a alteração ao servidor."),
        click.option(
            "--bruto", is_flag=True, help="Preserva o envelope de resultado da ferramenta."
        ),
    ):
        fn = decorator(fn)
    return fn


def _run(
    obj,
    name,
    args_json,
    campo,
    dados,
    chave,
    preparar,
    aprovacao,
    confirmar,
    bruto,
    extra=None,
    saida=None,
):
    if preparar and (confirmar or aprovacao is not None):
        raise click.UsageError("Separe a preparação e a execução em chamadas diferentes.")
    if [args_json, dados].count("-") > 1:
        raise click.UsageError("Use a entrada padrão uma vez.")
    data = fields(campo, read_json(args_json, obj=True))
    for key, value in (extra or {}).items():
        if value is not None:
            assign(data, key, value)
    for key, value in (
        ("dados", read_json(dados, obj=True) if dados is not None else None),
        ("request_id" if name in _APPOINTMENTS else "idempotency_key", chave),
        ("approval_id", aprovacao),
    ):
        if value is not None:
            assign(data, key, value)
    _guard_history_link(tool=name, alias=data.get("operation_id") if name in _API_TOOLS else None)
    if saida is not None:
        if name != "exportar_funil_crm" or bruto or confirmar or preparar:
            raise click.UsageError(
                "Use --saida somente na exportação do funil, sem --bruto ou opções de escrita."
            )
        return save_pipeline(obj, data, saida)
    _dispatch(obj, name, data, preparar, confirmar, bruto)


_APPOINTMENTS = {"cadastrar_compromisso", "editar_compromisso", "remover_compromisso"}
_BY_REFERENCE = _APPOINTMENTS | {
    "aprovar_plano_de_tarefas",
    "importar_extrato_bancario",
    "cadastrar_despesa",
    "editar_despesa",
    "cadastrar_prazo_manual",
    "parcelar_despesa",
    "restaurar_tarefa_da_lixeira",
    "restaurar_documento_da_lixeira",
    "restaurar_processo_da_lixeira",
    "aplicar_distribuicao_de_tarefas",
    "revisar_tarefa",
    "registrar_pagamento_de_despesa",
    "estornar_pagamento_de_despesa",
    "registrar_recebimento_de_honorario",
    "estornar_recebimento_de_honorario",
    "alterar_papel_do_integrante",
    "revogar_convite_ou_acesso",
    "gerar_resumo_ia_do_processo",
}
_API_TOOLS = {"processa_read_api", "processa_write_api", "processa_delete_api"}
_HISTORY_PATH = "/api/v1/office/timeline/hosted/migrations/upload-link"


def _local_operation(identifier):
    if not isinstance(identifier, str):
        return None
    if identifier.startswith("v1."):
        return local_alias(identifier)
    for route, operation in catalog()["operations"].items():
        if operation.get("operationId") == identifier:
            return local_route(*route.split(" ", 1))
    return None


def _guard_history_link(*, tool=None, alias=None, path=None):
    # The gateway accepts both the business alias and the OpenAPI operationId.
    if (
        tool == "preparar_envio_historico"
        or alias == "v1.timeline.historical_upload_link"
        or path == _HISTORY_PATH
        or (alias and alias == catalog()["operations"]["POST " + _HISTORY_PATH]["operationId"])
    ):
        raise click.UsageError(
            "Para guardar o link privado, use firmaos historico link ORIGEM --saida link.json. "
            "Para enviar diretamente, use firmaos historico enviar --origem ORIGEM."
        )


def _api_tool(spec):
    if not spec["mutating"]:
        return "processa_read_api"
    return "processa_delete_api" if spec["method"] == "DELETE" else "processa_write_api"


def _check_path(spec, path):
    if not isinstance(path, dict) or (
        "path" in spec and set(re.findall(r"{(\w+)}", spec["path"])) != set(path)
    ):
        raise click.UsageError("Preencha os parâmetros de rota com --rota conforme o contrato.")


def _validate_embedded(name, data, preparar, confirmar, offline):
    if name == "processa_describe_capability" and not offline:
        return  # Online discovery can describe an operation newer than this CLI.
    if name not in _API_TOOLS and name not in (
        "processa_submit_batch",
        "processa_describe_capability",
    ):
        return
    identifier = data.get("operation_id")
    spec = _local_operation(identifier)
    if not spec:
        raise click.UsageError("operation_id ausente do catálogo local. Confira firmaos operacoes.")
    if name == "processa_describe_capability":
        return
    if name == "processa_submit_batch":
        if not spec["batch"] or identifier != spec["alias"]:
            raise click.UsageError("Para lotes, use um alias de firmaos operacoes --em-lote.")
        if "identity_review_reason" in data:
            data["identity_review_reason"] = normalize_reason(
                identifier, data["identity_review_reason"]
            )
        keys, seen = set(), set()
        for position, item in enumerate(data["items"], start=1):
            _check_path(spec, item.get("path_parameters", {}))
            key = item.get("idempotency_key")
            if not valid_key(key) or key in keys:
                raise click.UsageError(f"Item {position} com chave inválida ou repetida.")
            keys.add(key)
            check_batch_conflict(
                identifier, item.get("path_parameters", {}), item["body"], seen, position
            )
            validate_business(identifier, item["body"])
        return
    expected = _api_tool(spec)
    if name != expected:
        raise click.UsageError(f"Ferramenta incompatível com a operação. Use {expected}.")
    validate_write(
        spec,
        data.get("idempotency_key"),
        data.get("approval_id"),
        preparar,
        confirmar,
        data.get("include_binary", False),
        dry_run=offline,
    )
    _check_path(spec, data.get("path_parameters") or {})
    _validate_operation(spec, data)


def _validate_operation(spec, data):
    validate_alias(spec, data)
    if spec.get("method") and spec.get("path"):
        profile = local_route(spec["method"], spec["path"])
        if profile:
            validate_business(profile["alias"], data.get("body"))


def _check_plan(client, expected):
    # Consult the current summary, never substitute a newer revision for the user's.
    plans = "consultar_planos_de_tarefas"
    if plans not in client.tools():
        return  # The server still enforces revision and counts at submission.
    result = client.call(plans, {"plan_id": expected["plan_id"], "limit": 1})
    rows = result.get("items") if isinstance(result, dict) else None
    current = rows[0] if isinstance(rows, list) and len(rows) == 1 else None
    if (
        not isinstance(current, dict)
        or current.get("invalid")
        or current.get("status") != "draft"
        or any(current.get(key) != value for key, value in expected.items())
    ):
        raise Failure(
            "Confira a revisão, os totais e os erros em firmaos tarefas planos antes da aprovação.",
            4,
        )


def _apply_confirmation(name, spec, data, preparar, confirmar):
    schema = spec.get("inputSchema")
    if not isinstance(schema, dict):
        raise Failure("A ferramenta não informou um contrato de entrada válido.", 5)
    props = schema.get("properties", {})
    if confirmar and not writing(spec):
        raise click.UsageError("Esta consulta dispensa --confirmar.")
    if name in _BY_REFERENCE and confirmar and not data.get("approval_id"):
        raise click.UsageError(
            "Use --preparar para solicitar a revisão. Para executar, informe --confirmar e --aprovacao."
        )
    if preparar:
        if confirmar or {"approval_id", "confirm", "confirmar", "prepare"} & data.keys():
            raise click.UsageError("Separe a preparação e a execução em chamadas diferentes.")
        # These tools request a proposal by omitting approval_id.
        if "prepare" not in props and (name not in _BY_REFERENCE or "approval_id" not in props):
            raise click.UsageError(
                "Esta ferramenta não aceita --preparar. Confira firmaos descrever " + name
            )
    # Never infer approval phrases, user_confirmation or account identity.
    for key in ("confirm", "confirmar", "prepare"):
        if key not in props:
            continue
        expected = preparar if key == "prepare" else preparar or confirmar
        if key in data and data[key] is not expected:
            raise click.UsageError(
                f"O campo {key} conflita com as opções --preparar e --confirmar."
            )
        if preparar or confirmar or key in schema.get("required", ()):
            data[key] = expected


def _emit_outcome(obj, result, *, written, raw=False):
    """MCP can carry an HTTP conflict inside a successful tools/call envelope."""
    if written:
        receipt = receipt_payload(unwrap(result, written=True) if raw else result)
        if isinstance(receipt, dict) and (
            receipt.get("http_status") == 409
            or receipt.get("status")
            in (
                "conflict",
                "financial_duplicate",
                "financial_duplicate_changed",
                "financial_duplicate_review_required",
            )
        ):
            obj["emit"](result)
            raise click.exceptions.Exit(1)
    obj["emit"](result)


def _dispatch(obj, name, data, preparar, confirmar, bruto=False):
    offline = obj["dry_run"]
    client = None if offline else obj["client"]()
    spec = local_tool(name) if offline else client.describe(name)
    _apply_confirmation(name, spec, data, preparar, confirmar)
    grouped = grouped_operation(name, data)
    written = grouped["mutating"] if grouped else writing(spec)
    if offline:
        result = simulation(name, data, confirmar)
        if name in _BY_REFERENCE:
            result["preparar"] = not data.get("approval_id")
    else:
        if written:
            check_write(spec, confirmar or preparar)
        validate_inputs(name, data, schema=spec["inputSchema"])
    if grouped and written:
        validate_write(
            grouped,
            data.get("idempotency_key"),
            data.get("approval_id"),
            preparar,
            confirmar,
            dry_run=offline,
        )
        validate_business(grouped["alias"], data["request"].get("payload"))
    validate_business(name, data.get("dados"))
    _validate_embedded(name, data, preparar, confirmar, offline)
    if offline:
        return obj["emit"](result)
    if preparar and name == "aprovar_plano_de_tarefas":
        _check_plan(client, data["dados"])
    result = client.call(name, data, raw=True) if bruto else client.call(name, data)
    if name in ("processa_describe_capability", "processa_list_capabilities"):
        descriptor = unwrap(result) if bruto else result
        if name == "processa_describe_capability":
            checked_descriptor(descriptor)
        else:
            operation_rows(descriptor)
    if name == "processa_submit_batch":
        receipt = unwrap(result) if bruto else result
        counts = check_batch_result(receipt, data["operation_id"], data["items"])
        obj["emit"](result)
        return raise_for_batch_errors(counts)
    _emit_outcome(obj, result, written=written, raw=bruto)


@click.command("executar")
@click.argument("nome")
@click.option(
    "--saida",
    type=click.Path(path_type=Path, dir_okay=False),
    help="Arquivo CSV novo para exportar_funil_crm.",
)
@_inputs
@click.pass_obj
def execute(obj, nome, **kwargs):
    """Execute uma ferramenta pelo nome exato de tools/list."""
    _run(obj, nome, **kwargs)


def _central_operation(
    obj, action, rota, filtro, corpo, chave, aprovacao, preparar, confirmar, binario
):
    if rota or filtro or confirmar or aprovacao is not None or binario:
        raise click.UsageError(
            "Esta ação da Central só prepara pedidos. Use --corpo @dados.json --chave CHAVE_UNICA --preparar."
        )
    if not preparar and corpo is None and chave is None:
        return obj["emit"](action)
    if not preparar or corpo is None:
        raise click.UsageError(
            "Para preparar o pedido, informe --corpo @dados.json --chave CHAVE_UNICA --preparar."
        )
    validate_write({"mutating": True}, chave, None, True, False)
    name = action["operation_id"]
    payload = read_json(corpo, obj=True)
    args = {"operacao": name, "dados": payload, "idempotency_key": chave}
    if obj["dry_run"]:
        result = simulation(CENTRAL_PREPARE, args, False)
        result["preparar"] = True
        result["validacao"] += " O contrato dos dados da Central exige uma conexão operacional."
        return obj["emit"](result)
    validate_inputs(name, payload, schema=action["dados"]["campos"])
    # Preparing a request is the only operation authorized by --preparar.
    client = obj["client"]()
    validate_inputs(CENTRAL_PREPARE, args, schema=client.describe(CENTRAL_PREPARE)["inputSchema"])
    obj["emit"](client.call(CENTRAL_PREPARE, args))


@click.command("operacao")
@click.argument("alias")
@click.option("--rota", multiple=True, help="Parâmetro do caminho, por exemplo process_id=UUID.")
@click.option("--filtro", multiple=True, help="Parâmetro de consulta, por exemplo limit:=5.")
@click.option("--corpo", help="JSON, @arquivo ou - para stdin.")
@click.option("--arquivo", help="Extrato CSV/OFX. A chamada MCP completa admite até 512 KiB.")
@click.option("--form", multiple=True, help="Campo do extrato, por exemplo account_id=UUID.")
@click.option("--chave")
@click.option("--aprovacao")
@click.option("--preparar", is_flag=True)
@click.option("--confirmar", is_flag=True)
@click.option("--binario", is_flag=True, help="Inclui o conteúdo binário se permitido.")
@click.pass_obj
def operation(
    obj, alias, rota, filtro, corpo, arquivo, form, chave, aprovacao, preparar, confirmar, binario
):
    """Use uma operação v1.* ou consulte uma ação da Central pelo nome.

    Na Central, use --corpo @dados.json --chave CHAVE_UNICA --preparar
    para solicitar a prévia. A aprovação e a execução são separadas.

    Para v1.finance.preview_hosted_statement, informe --arquivo extrato.csv
    --form account_id=UUID. Em v1.finance.commit_hosted_statement repita os dados
    com --form preview_digest=HASH --chave UUID --preparar. Após a aprovação,
    troque --preparar por --confirmar --aprovacao UUID.
    """
    if alias in STATEMENTS:
        if rota or filtro or corpo is not None or binario:
            raise click.UsageError(
                "Para extratos use --arquivo e --form, sem rota, filtro, corpo ou binário."
            )
        name, data = statement_arguments(
            alias, arquivo, fields(form), chave, aprovacao, preparar, confirmar
        )
        return _dispatch(obj, name, data, preparar, confirmar)
    if arquivo is not None or form:
        raise click.UsageError(
            "As opções --arquivo e --form são exclusivas da prévia e da importação de extratos."
        )
    if not alias.startswith("v1.") and _local_operation(alias) is None:
        action = central_action(None if obj["dry_run"] else obj["client"](), alias)
        if action:
            return _central_operation(
                obj, action, rota, filtro, corpo, chave, aprovacao, preparar, confirmar, binario
            )
    invoke_alias(
        obj,
        alias,
        fields(rota),
        fields(filtro),
        read_json(corpo),
        chave,
        aprovacao,
        preparar,
        confirmar,
        binario,
    )


def invoke_alias(
    obj,
    alias,
    path,
    query,
    body,
    chave,
    aprovacao,
    preparar,
    confirmar,
    binario=False,
    *,
    spec=None,
):
    _guard_history_link(alias=alias)
    if alias in STATEMENTS:
        raise click.UsageError(
            f"Use firmaos operacao {alias} --arquivo extrato.csv --form account_id=UUID."
        )
    if preparar and (aprovacao is not None or confirmar):
        raise click.UsageError("Separe a preparação e a execução.")
    offline = obj["dry_run"]
    client = None if offline else obj["client"]()
    if spec is None:
        spec = (
            _local_operation(alias)
            if offline
            else checked_descriptor(describe_alias(client, alias))
        )
    if not spec:
        raise click.UsageError("Operação ausente do catálogo local. Confira firmaos operacoes.")
    if "path" not in spec and (bundled := _local_operation(alias)):
        spec = {**bundled, **spec}
    _guard_history_link(alias=spec.get("alias"), path=spec.get("path"))
    validate_write(spec, chave, aprovacao, preparar, confirmar, binario, dry_run=offline)
    _check_path(spec, path)
    args = {"operation_id": alias}
    if path:
        args["path_parameters"] = path
    if query:
        args["query"] = query
    if body is not None:
        args["body"] = body
    if binario:
        args["include_binary"] = True
    if chave:
        args.update(idempotency_key=chave, confirm=preparar or confirmar, prepare=preparar)
    if aprovacao:
        args["approval_id"] = aprovacao
    tool = _api_tool(spec)
    if offline:
        result = simulation(tool, args, confirmar)
        _validate_operation(spec, args)
        result["validacao"] += " Filtros e corpo conferidos quando há contrato local da API."
        return obj["emit"](result)
    validate_inputs(tool, args)
    _validate_operation(spec, args)
    if tool not in spec.get("ferramentas", []) and tool not in client.tools():
        # The dedicated shortcut can be advertised ahead of the generic tool.
        raise Failure(
            "Use firmaos executar com a ferramenta específica do contrato: "
            + ", ".join(spec.get("ferramentas", [])),
            4,
        )
    _emit_outcome(obj, client.call(tool, args), written=spec["mutating"])


# Named shortcuts are convenience wrappers. The dynamic catalog remains authoritative.
SHORTCUTS = {
    "tarefas": {
        "listar": "listar_tarefas",
        "ver": "consultar_tarefa tarefa_id",
        "criar": "cadastrar_tarefa",
        "editar": "editar_tarefa task_id",
        "concluir": "concluir_tarefa tarefa_id",
        "arquivar": "arquivar_tarefa task_id",
        "kanban": "consultar_kanban_de_tarefas",
        "planos": "consultar_planos_de_tarefas",
        "adicionar-lote": "adicionar_lote_ao_plano_de_tarefas",
        "aprovar-plano": "aprovar_plano_de_tarefas",
        "retomar-plano": "retomar_plano_de_tarefas",
        "arquivos": "listar_arquivos_da_tarefa tarefa_id",
        "comentarios": "listar_comentarios_da_tarefa tarefa_id",
        "comentar": "comentar_tarefa tarefa_id",
    },
    "clientes": {
        "listar": "listar_clientes",
        "ver": "consultar_cliente cliente_id",
        "criar": "cadastrar_cliente",
        "editar": "editar_cliente client_id",
        "pessoas": "listar_pessoas_do_escritorio",
    },
    "processos": {
        "listar": "listar_processos",
        "ver": "consultar_processo processo_id",
        "criar": "cadastrar_processo",
        "editar": "editar_processo process_id",
        "dossie": "consultar_dossie_processo processo_id",
        "responsavel": "consultar_responsavel_do_processo processo_id",
        "atribuir": "definir_responsavel_do_processo processo_id",
        "instancia": "cadastrar_instancia_do_processo processo_id",
        "relacionar": "relacionar_processos_judiciais processo_id",
    },
    "andamentos": {
        "listar": "listar_andamentos processo_id",
        "ver": "consultar_andamento andamento_id",
        "lancar": "lancar_andamento",
    },
    "agenda": {
        "listar": "listar_compromissos",
        "ver": "consultar_compromisso compromisso_id",
        "criar": "cadastrar_compromisso",
        "editar": "editar_compromisso compromisso_id",
    },
    "prazos": {
        "listar": "listar_prazos processo_id",
        "escritorio": "listar_prazos_do_escritorio",
        "ver": "consultar_prazo prazo_id",
        "criar": "cadastrar_prazo_manual",
        "calcular": "calcular_prazo_juridico",
    },
    "financeiro": {
        "despesas": "listar_despesas",
        "lancar-despesa": "cadastrar_despesa",
        "editar-despesa": "editar_despesa despesa_id",
        "movimentacoes": "listar_movimentacoes",
        "honorarios": "listar_honorarios",
        "honorario": "consultar_honorario honorario_id",
    },
    "crm": {
        "funis": "listar_funis_crm",
        "quadro": "consultar_quadro_crm",
        "contatos": "listar_contatos",
        "contato": "consultar_contato contato_id",
        "oportunidades": "listar_oportunidades",
        "oportunidade": "consultar_oportunidade oportunidade_id",
        "acao": "processa_crm_v1",
    },
    "conhecimento": {"artigos": "buscar_artigos", "procedimentos": "buscar_procedimentos"},
}


def _shortcut(name, target):
    tool, *keys = target.split()

    help_text = f"Atalho para {tool}. Veja os campos com firmaos descrever {tool}."
    if tool == "aprovar_plano_de_tarefas":
        help_text += (
            " Use --dados com plan_id, revision, total, batches e created de tarefas planos "
            "e --chave CHAVE --preparar. Depois da aprovação, repita os dados e a mesma chave "
            "com --confirmar --aprovacao UUID."
        )

    @click.command(name, help=help_text)
    @_inputs
    @click.pass_obj
    def command(obj, identificador=None, busca=None, limite=None, inicio=None, **args):
        extra = {"q": busca, "limit": limite, "offset": inicio}
        if "categoria" in args:
            extra["categoria"] = args.pop("categoria")
        if keys:
            extra[keys[0]] = identificador
        _run(obj, tool, extra=extra, **args)

    if keys:
        command = click.argument("identificador")(command)
    if tool == "listar_processos":
        command = click.option(
            "--categoria",
            type=click.Choice(["judicial", "administrative"]),
            help="O servidor lista processos administrativos por padrão. Use judicial para processos judiciais.",
        )(command)
    if tool in {"listar_clientes", "listar_processos", "listar_tarefas"}:
        command = click.option("--busca")(command)
    if tool in {
        "listar_clientes",
        "listar_processos",
        "listar_tarefas",
        "listar_andamentos",
        "listar_prazos",
        "listar_meu_dia",
        "consultar_planos_de_tarefas",
    }:
        plans = tool == "consultar_planos_de_tarefas"
        command = click.option("--limite", type=click.IntRange(1, 100 if plans else 50))(command)
        command = click.option(
            "--inicio", type=click.IntRange(0, 2_147_483_647 if plans else 100_000)
        )(command)
    return command


def register(group):
    for command in (who, tools, describe, execute, search, operations, operation):
        group.add_command(command)
    group.add_command(_shortcut("hoje", "listar_meu_dia"))
    for name, mapping in SHORTCUTS.items():
        sub = click.Group(name, help=f"Atalhos de {name}. A disponibilidade depende do perfil.")
        for action, target in mapping.items():
            sub.add_command(_shortcut(action, target))
        group.add_command(sub)

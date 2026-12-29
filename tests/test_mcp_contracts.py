"""Regression checks use only the CLI's bundled contracts and a recording transport."""

import base64
import json

import pytest
from click.testing import CliRunner
from file_permissions import create_link

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos.core.contracts import _catalog, local_alias, local_route, local_tool
from cli_anything.firmaos.core.mcp import Failure
from cli_anything.firmaos.core.parameters import preview
from cli_anything.firmaos.tools import SHORTCUTS

ACCOUNT = "00000000-0000-4000-8000-000000000001"
REQUEST = "00000000-0000-4000-8000-000000000002"
APPROVAL = "00000000-0000-4000-8000-000000000003"
CNJ = "0000001-60.2025.8.17.0001"
STAMP = "2026-01-02T10:00:00-03:00"
PLAN = {"plan_id": ACCOUNT, "revision": REQUEST, "total": 101, "batches": 2, "created": 0}
PREVIEW = "v1.finance.preview_hosted_statement"
IMPORT = "v1.finance.commit_hosted_statement"


def invoke(*args, expected=0):
    response = CliRunner().invoke(entry.cli, ["--json", *args])
    assert response.exit_code == expected, (response.output, response.exception)
    return response.output if expected else json.loads(response.stdout)


class Recorder:
    def __init__(self, *names):
        self.allowed = {name: {"name": name, **local_tool(name)} for name in names}
        self.sent = []
        self.responses = {}

    def tools(self):
        return self.allowed

    def describe(self, name):
        if name not in self.allowed:
            raise Failure("Ferramenta indisponível nesta conexão", 3)
        return self.allowed[name]

    def call(self, name, data, **kwargs):
        assert name in self.allowed
        self.sent.append((name, data))
        return self.responses.get(name, {"sent": name})

    def close(self):
        pass


@pytest.fixture
def online(monkeypatch):
    def install(*names):
        recorder = Recorder(*names)
        monkeypatch.setattr(entry, "McpClient", lambda *a, **kw: recorder)
        return recorder

    return install


@pytest.fixture
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("offline simulation opened an MCP connection")

    monkeypatch.setattr(entry, "McpClient", refuse)
    monkeypatch.setattr(entry, "Auth", refuse)
    monkeypatch.setattr(entry.native, "Personal", refuse)


def test_offline_catalog_is_complete_and_self_contained():
    catalog = _catalog()
    for commands in SHORTCUTS.values():
        for target in commands.values():
            assert "inputSchema" in local_tool(target.split()[0])
    assert len(catalog["aliases"]) == 627
    assert len(catalog["tools"]) == 589
    assert sum(len(spec["services"]) for spec in catalog["tools"].values()) == 590
    for alias, spec in catalog["aliases"].items():
        assert local_route(spec["method"], spec["path"]) == local_alias(alias)

    def check_refs(data):
        if isinstance(data, dict):
            if "$ref" in data:
                assert data["$ref"].startswith("#/")
            for field in data.values():
                check_refs(field)
        elif isinstance(data, list):
            for field in data:
                check_refs(field)

    check_refs(catalog)


@pytest.mark.parametrize("action", ["--preparar", "--confirmar"])
def test_offline_and_live_shortcut_have_same_arguments(online, action):
    server = online("cadastrar_tarefa")
    cmd = ["tarefas", "criar", "--dados", '{"title":"Exemplo"}', "--chave", "exemplo-01", action]
    result = invoke("--dry-run", *cmd)
    assert result["catalogo_cli"] and result["permissoes_verificadas"] is False
    assert result["argumentos"]["confirm"] is True
    assert result["argumentos"]["prepare"] is (action == "--preparar")
    assert not server.sent
    invoke(*cmd)
    assert server.sent == [("cadastrar_tarefa", result["argumentos"])]


@pytest.mark.parametrize(
    "name,data",
    [
        ("criar_anotacao", {"dados": {"title": "Nota", "content": "Texto", "client_id": ACCOUNT}}),
        (
            "editar_anotacao",
            {"anotacao_id": ACCOUNT, "dados": {"title": "Novo", "expected_updated_at": STAMP}},
        ),
        ("reativar_ficha_da_pessoa", {"pessoa_id": ACCOUNT, "revisao_esperada": STAMP}),
        (
            "importar_transcricao_da_reuniao",
            {
                "dados": {
                    "request_id": REQUEST,
                    "title": "Teste",
                    "text": "Fala fictícia",
                    "starts_at": STAMP,
                    "ends_at": STAMP.replace("T10", "T11"),
                }
            },
        ),
    ],
)
def test_confirmation_in_portuguese_matches_the_contract(online, name, data):
    server = online(name)
    cmd = ["executar", name, "--args", json.dumps(data), "--chave", REQUEST]
    for prefix in [[], ["--dry-run"]]:
        invoke(*prefix, *cmd, "--confirmar", "--campo", "confirmar:=false", expected=2)
    invoke(*cmd, expected=2)
    result = invoke("--dry-run", *cmd, "--confirmar")
    expected = {**data, "idempotency_key": REQUEST, "confirmar": True}
    assert result["executar"] is True and result["argumentos"] == expected
    assert not server.sent
    invoke(*cmd, "--confirmar")
    invoke(*cmd, "--confirmar", "--campo", "confirmar:=true")
    assert server.sent == [(name, expected), (name, expected)]


@pytest.mark.parametrize(
    "options",
    [
        ["--confirmar", "--campo", "confirm:=false"],
        ["--confirmar", "--campo", "confirm:=1"],
        ["--confirmar", "--args", '{"prepare":true}'],
        ["--campo", "confirm:=true"],
        ["--preparar", "--campo", "confirm:=false"],
    ],
)
def test_disallow_conflicting_write_flags_in_any_mode(online, options):
    server = online("cadastrar_tarefa")
    cmd = ["tarefas", "criar", "--chave", REQUEST, "--dados", '{"title":"Exemplo"}']
    invoke("--dry-run", *cmd, *options, expected=2)
    invoke(*cmd, *options, expected=2)
    assert not server.sent


def test_preview_without_authorization_never_sets_confirm(online):
    server = online("processa_describe_capability", "processa_write_api")
    server.responses["processa_describe_capability"] = local_alias("v1.tasks.create")
    cmd = ["operacao", "v1.tasks.create", "--corpo", '{"title":"Exemplo"}', "--chave", REQUEST]
    raw = [
        "executar",
        "processa_write_api",
        "--campo",
        "operation_id=v1.tasks.create",
        "--campo",
        'body:={"title":"Exemplo"}',
        "--chave",
        REQUEST,
    ]
    for route in [cmd, raw]:
        preview = invoke("--dry-run", *route)
        assert preview["executar"] is False and preview["argumentos"]["confirm"] is False
        invoke(*route, expected=2)
    assert all(tool != "processa_write_api" for tool, _ in server.sent)
    for option in ("--confirmar", "--preparar"):
        expected = invoke("--dry-run", *cmd, option)["argumentos"]
        assert invoke("--dry-run", *raw, option)["argumentos"] == expected
        invoke(*cmd, option)
        invoke(*raw, option)
        assert server.sent[-2:] == [("processa_write_api", expected)] * 2


@pytest.mark.parametrize(
    "name,args",
    [
        ("processa_read_api", ["--campo", "operation_id=v1.nao.existe"]),
        (
            "processa_write_api",
            ["--campo", "operation_id=v1.nao.existe", "--chave", REQUEST, "--confirmar"],
        ),
        (
            "processa_delete_api",
            ["--campo", "operation_id=v1.nao.existe", "--chave", REQUEST, "--preparar"],
        ),
        ("processa_read_api", ["--campo", "operation_id=v1.tasks.create"]),
        (
            "processa_delete_api",
            ["--campo", "operation_id=v1.tasks.create", "--chave", REQUEST, "--confirmar"],
        ),
        (
            "processa_write_api",
            ["--campo", "operation_id=v1.tasks.create", "--chave", REQUEST, "--preparar"],
        ),
        (
            "processa_write_api",
            [
                "--campo",
                "operation_id=v1.tasks.create",
                "--campo",
                "body:={}",
                "--chave",
                REQUEST,
                "--confirmar",
            ],
        ),
        ("processa_read_api", ["--campo", "operation_id=v1.tasks.get"]),
        (
            "processa_read_api",
            ["--campo", "operation_id=v1.tasks.list", "--campo", 'query:={"limit":20.0}'],
        ),
        (
            "processa_read_api",
            ["--campo", "operation_id=v1.tasks.list", "--campo", 'query:={"limit":true}'],
        ),
        (
            "processa_read_api",
            ["--campo", "operation_id=v1.tasks.list", "--campo", 'query:={"limit":201}'],
        ),
        (
            "processa_submit_batch",
            [
                "--campo",
                "operation_id=v1.tasks.list",
                "--campo",
                'items:=[{"body":{},"idempotency_key":"exemplo-1"}]',
                "--preparar",
            ],
        ),
    ],
)
def test_generic_transports_check_embedded_operation(online, name, args):
    server = online(name)
    invoke("--dry-run", "executar", name, *args, expected=2)
    invoke("executar", name, *args, expected=2)
    assert not server.sent


@pytest.mark.parametrize(
    "alias,args,extra",
    [
        ("v1.tasks.delegation_candidates", [], f"task_id={ACCOUNT}"),
        ("v1.crm.agent_configuration", [], "environment=training"),
        (
            "v1.clients.delete",
            ["--rota", f"client_id={ACCOUNT}", "--chave", REQUEST, "--preparar"],
            f"expected_updated_at={STAMP}",
        ),
    ],
)
def test_profile_filters_also_checked_against_online_alias(online, alias, args, extra):
    name = "processa_describe_capability"
    server = online(name, "processa_read_api", "processa_delete_api")
    local = local_alias(alias)
    server.responses[name] = {key: local[key] for key in ("alias", "mutating", "method", "path")}
    cmd = ["operacao", alias, *args]
    invoke("--dry-run", *cmd, expected=2)
    invoke(*cmd, expected=2)
    assert all(tool == name for tool, _ in server.sent)
    preview = invoke("--dry-run", *cmd, "--filtro", extra)
    invoke(*cmd, "--filtro", extra)
    assert server.sent[-1] == (preview["ferramenta"], preview["argumentos"])


def test_raw_operation_id_and_offline_discovery(offline):
    name = entry.native.definition("GET", local_alias("v1.tasks.list")["path"])["operationId"]
    result = invoke("--dry-run", "executar", "processa_read_api", "--campo", f"operation_id={name}")
    assert result["argumentos"]["operation_id"] == name
    invoke(
        "--dry-run",
        "executar",
        "processa_describe_capability",
        "--campo",
        "operation_id=v1.nao.existe",
        expected=2,
    )


@pytest.mark.parametrize("value", [True, False, 1.0, 1.5, 50.9, "2", None, 0, 51])
def test_json_pagination_exact_integer_in_every_mode(online, value):
    server = online("listar_tarefas")
    for cmd in (["tarefas", "listar"], ["executar", "listar_tarefas"]):
        for flags in (
            ["--args", json.dumps({"limit": value})],
            ["--campo", "limit:=" + json.dumps(value)],
        ):
            invoke("--dry-run", *cmd, *flags, expected=2)
            invoke(*cmd, *flags, expected=2)
    assert not server.sent


def test_live_pagination_tracks_connection_and_nested_parameters(online):
    name = "listar_tarefas"
    server = online(name, "portal_listar_processos", "processa_tasks_v1")
    # A narrower connection must take precedence without changing the bundled schema.
    server.allowed[name] = json.loads(json.dumps(server.allowed[name]))
    server.allowed[name]["inputSchema"]["properties"]["limit"]["maximum"] = 3
    invoke("tarefas", "listar", "--limite", "4", expected=2)
    invoke("executar", name, "--campo", "limit:=4", expected=2)
    for prefix in ([], ["--dry-run"]):
        invoke(*prefix, "executar", "portal_listar_processos", "--campo", "inicio:=2.0", expected=2)
        invoke(
            *prefix, "executar", "portal_listar_processos", "--campo", "limite:=true", expected=2
        )
        invoke(
            *prefix,
            "executar",
            "processa_tasks_v1",
            "--campo",
            'request:={"action":"list","offset":1.0}',
            "--confirmar",
            expected=2,
        )
    assert not server.sent
    invoke("tarefas", "listar", "--campo", "limit:=3")
    assert server.sent == [(name, {"limit": 3})]


@pytest.mark.parametrize(
    "value,code", [("Pós-venda · Ac\u0327a\u0303o (1)/_A", 0), ("Nome 💡", 2), ("Nome ١", 2)]
)
def test_unicode_pattern_for_crm_view_names(online, value, code):
    name = "gerenciar_visao_funil_crm"
    server = online(name)
    command = {
        "request_id": REQUEST,
        "reason": "Salvar visão",
        "confirm": True,
        "preview_digest": "a" * 64,
        "operation": {
            "action": "save_view",
            "name": value,
            "share": None,
            "view": "Geral",
            "calendar": "list",
            "filters": {},
        },
    }
    args = ["executar", name, "--args", json.dumps({"comando": command}), "--confirmar"]
    invoke("--dry-run", *args, expected=code)
    invoke(*args, expected=code)
    assert len(server.sent) == int(code == 0)


@pytest.mark.parametrize(
    "args",
    [
        ["executar", "inexistente"],
        ["executar", "listar_tarefas", "--campo", "limiit:=3"],
        ["tarefas", "criar", "--dados", "{}", "--chave", "exemplo-01"],
        ["tarefas", "criar", "--dados", '{"title":"Teste"}', "--confirmar"],
        ["tarefas", "ver", "nao-e-uuid"],
        ["tarefas", "listar", "--preparar"],
        ["tarefas", "listar", "--campo", "limit:=51"],
        ["operacao", "v1.tasks.inexistente"],
        ["operacao", "v1.tasks.list", "--confirmar"],
        ["operacao", "v1.tasks.archive", "--chave", "exemplo-01", "--confirmar"],
        ["operacao", "v1.tasks.create", "--chave", "curta", "--confirmar"],
        ["operacao", "v1.tasks.create", "--chave", "exemplo-01", "--binario"],
        ["operacao", "v1.tasks.create", "--chave", "exemplo-01", "--preparar", "--confirmar"],
    ],
)
def test_invalid_simulation_is_rejected_before_auth(offline, args):
    invoke("--dry-run", *args, expected=2)


def test_alias_simulation_is_offline(offline):
    preview = invoke(
        "--dry-run",
        "operacao",
        "v1.tasks.create",
        "--corpo",
        '{"title":"Teste"}',
        "--chave",
        "exemplo-01",
        "--preparar",
    )
    assert preview["ferramenta"] == "processa_write_api"
    assert preview["argumentos"] == {
        "operation_id": "v1.tasks.create",
        "body": {"title": "Teste"},
        "confirm": True,
        "prepare": True,
        "idempotency_key": "exemplo-01",
    }
    read = invoke("--dry-run", "operacao", "v1.tasks.list")
    assert read["ferramenta"] == "processa_read_api"


HISTORY = "v1.timeline.historical_upload_link"
HISTORY_TOOL = "preparar_envio_historico"
HISTORY_PATH = "/api/v1/office/timeline/hosted/migrations/upload-link"
HISTORY_URL = "https://app.firmaos.com.br/mcp/historico#office=1&request=MARCADOR_PRIVADO"


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(
    "cmd",
    [
        ["executar", HISTORY_TOOL, "--campo", "source_system=Exemplo"],
        ["executar", HISTORY_TOOL, "--args", '{"source_system":"Exemplo"}', "--bruto"],
        ["executar", HISTORY_TOOL, "--campo", "source_system=Exemplo", "--saida", "link.json"],
        ["operacao", HISTORY, "--corpo", '{"source_system":"Exemplo"}'],
        ["executar", "processa_read_api", "--campo", f"operation_id={HISTORY}"],
        [
            "executar",
            "processa_read_api",
            "--args",
            json.dumps({"operation_id": HISTORY}),
            "--bruto",
        ],
        ["api", "executar", "POST", HISTORY_PATH],
        ["api", "executar", "POST", HISTORY_PATH, "--sessao", "sessao.json"],
    ],
)
def test_history_link_requires_private_output_before_any_request(offline, dry, cmd):
    error = invoke(*(["--dry-run"] if dry else []), *cmd, expected=2)
    assert "historico link" in error and "--saida" in error


def test_history_link_cannot_be_requested_by_openapi_name(offline):
    name = entry.native.definition("POST", HISTORY_PATH)["operationId"]
    invoke("executar", "processa_read_api", "--campo", f"operation_id={name}", expected=2)
    invoke("operacao", name, expected=2)


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("machine", [False, True])
def test_unexpected_history_ticket_never_printed_in_results_or_errors(online, raw, machine):
    server = online("listar_tarefas")
    payload = {"upload_url": HISTORY_URL}
    block = json.dumps(payload).replace("/", "\\/")
    server.responses["listar_tarefas"] = (
        {"content": [{"type": "text", "text": block}]} if raw else {"result": [payload]}
    )
    cmd = (["--json"] if machine else []) + ["tarefas", "listar"] + (["--bruto"] if raw else [])
    result = CliRunner().invoke(entry.cli, cmd)
    assert result.exit_code == 4 and "historico link" in result.output
    assert "MARCADOR_PRIVADO" not in result.output
    assert "MARCADOR_PRIVADO" not in str(Failure(block))


def test_redacts_review_receipts_at_any_depth_and_on_invalid_input(offline):
    payload = {
        "approval_id": APPROVAL,
        "approve": True,
        "identity_review_receipt": "PROVA-PRIVADA",
        "reviewed_payload_digest": "c" * 64,
        "user_confirmation": "FRASE-PRIVADA",
    }
    output = invoke(
        "--dry-run",
        "executar",
        "processa_decide_approval_chat",
        "--args",
        json.dumps(payload),
        "--confirmar",
    )
    for record in (output["argumentos"], preview({"result": [payload]})["result"][0]):
        assert record["identity_review_receipt"] == record["user_confirmation"] == "[privado]"
    payload["reviewed_payload_digest"] = "INVÁLIDO"
    error = invoke(
        "--dry-run",
        "executar",
        "processa_decide_approval_chat",
        "--args",
        json.dumps(payload),
        expected=2,
    )
    assert all(x not in error for x in ("INVÁLIDO", "PROVA-PRIVADA", "FRASE-PRIVADA"))


def test_plan_prepares_and_replays_only_expected_fields(online):
    prepare = "aprovar_plano_de_tarefas"
    read = "consultar_planos_de_tarefas"
    server = online(prepare, read)
    server.responses[read] = {"items": [{**PLAN, "status": "draft", "invalid": 0}]}
    cmd = ["tarefas", "aprovar-plano", "--dados", json.dumps(PLAN), "--chave", "exemplo-01"]
    expected = {"dados": PLAN, "idempotency_key": "exemplo-01"}
    assert invoke("--dry-run", *cmd, "--preparar")["argumentos"] == expected
    invoke(*cmd, "--preparar", "--campo", f"approval_id={APPROVAL}", expected=2)
    invoke(*cmd, "--preparar", "--aprovacao", APPROVAL, expected=2)
    assert not server.sent
    invoke(*cmd, "--preparar")
    invoke(*cmd, "--confirmar", "--aprovacao", APPROVAL)
    assert server.sent == [
        (read, {"plan_id": ACCOUNT, "limit": 1}),
        (prepare, expected),
        (prepare, {**expected, "approval_id": APPROVAL}),
    ]


@pytest.mark.parametrize(
    "changed", [{"revision": APPROVAL}, {"invalid": 1}, {"total": 100}, {"status": "approved"}]
)
def test_stale_plan_cannot_be_prepared(online, changed):
    read = "consultar_planos_de_tarefas"
    server = online("aprovar_plano_de_tarefas", read)
    server.responses[read] = {"items": [{**PLAN, "status": "draft", "invalid": 0, **changed}]}
    invoke(
        "tarefas",
        "aprovar-plano",
        "--dados",
        json.dumps(PLAN),
        "--chave",
        "exemplo-01",
        "--preparar",
        expected=4,
    )
    assert [name for name, _ in server.sent] == [read]


@pytest.mark.parametrize(
    "identity,other",
    [
        ("portal_meu_acesso", "portal_listar_processos"),
        ("consultar_escritorio_atual", "listar_processos"),
    ],
)
def test_discovery_no_office_alias_catalog(online, identity, other):
    server = online(identity, other)
    assert invoke("quem-sou")["sent"] == identity
    assert {i["operacao"] for i in invoke("operacoes")} == {identity, other}
    assert invoke("buscar", "processos")["total"] == 1
    assert invoke("buscar", "processos", "--modo", "alteracao")["total"] == 0
    assert invoke("operacoes", "--em-lote") == []
    assert "firmaos operacoes" in invoke("descrever", "v1.tasks.list", expected=3)
    assert server.sent == [(identity, {})]


def test_discovery_uses_authorized_office_contract(online):
    discover = "processa_encontrar_operacao"
    catalog = "processa_list_capabilities"
    server = online(discover, catalog)
    server.responses[catalog] = [
        {"operation_id": "v1.tasks.list", "efeito": "consulta", "ferramentas": ["listar_tarefas"]}
    ]
    assert invoke("operacoes")[0]["operacao"] == "v1.tasks.list"
    assert invoke("buscar", "tarefas")["sent"] == discover


@pytest.mark.parametrize("operational", [True, False])
def test_central_never_infers_user_or_requests_protected_list_when_read_only(online, operational):
    catalog = "listar_operacoes_da_central"
    prepare = "preparar_operacao_da_central"
    server = online("listar_escritorios_da_central", *([catalog, prepare] if operational else []))
    server.responses[catalog] = {"criar_exemplo": {"titulo": "Exemplo sintético", "campos": {}}}
    who = invoke("quem-sou")
    assert who["servico"] == "central" and not who["identidade_disponivel"]
    assert who["escopo"] == ("operacao" if operational else "consulta")
    assert invoke("operacoes", "--tipo", "consulta")
    assert not server.sent
    result = invoke("buscar", "sintetico")
    assert result["total"] == int(operational)
    if operational:
        assert result["operacoes"][0]["ferramentas"] == [prepare]
        assert "criar_exemplo" in {op["operacao"] for op in invoke("operacoes")}
        assert server.sent == [(catalog, {}), (catalog, {})]
    else:
        assert not server.sent


CENTRAL_LIST = "listar_operacoes_da_central"
CENTRAL_PREPARE = "preparar_operacao_da_central"
CENTRAL_NAMES = local_tool(CENTRAL_PREPARE)["inputSchema"]["properties"]["operacao"]["enum"]


def test_all_central_actions_are_described_and_only_prepare_on_request(online):
    server = online(CENTRAL_LIST, CENTRAL_PREPARE, "executar_operacao_da_central")
    assert len(CENTRAL_NAMES) == 15
    fields = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}
    actions = {name: {"titulo": name, "campos": fields} for name in CENTRAL_NAMES}
    actions["renovar_ativacao_sem_envio"]["execution"] = "private_transfer"
    server.responses[CENTRAL_LIST] = actions
    compact = invoke("operacoes")
    assert {row["operacao"] for row in compact if row["categoria"] == "acao"} == set(CENTRAL_NAMES)
    assert {row["operacao"] for row in compact if row["categoria"] == "ferramenta"} == set(
        server.tools()
    )
    assert invoke("descrever", CENTRAL_PREPARE)["name"] == CENTRAL_PREPARE
    assert server.sent == [(CENTRAL_LIST, {})]
    for name in CENTRAL_NAMES:
        server.sent.clear()
        row = invoke("descrever", name)
        assert row == invoke("operacao", name)
        assert row["dados"] == actions[name]
        assert row["ferramentas"] == [CENTRAL_PREPARE]
        assert f"executar {CENTRAL_PREPARE} --campo operacao={name}" in row["comando"]
        assert "--confirmar" in row["comando"]
        assert server.sent == [(CENTRAL_LIST, {})] * 2
        cmd = ["operacao", name, "--corpo", '{"title":"Teste"}', "--chave", REQUEST, "--preparar"]
        preview = invoke("--dry-run", *cmd)
        assert not preview["permissoes_verificadas"] and preview["executar"] is False
        assert preview["preparar"] and preview["ferramenta"] == CENTRAL_PREPARE
        assert preview["argumentos"] == {
            "operacao": name,
            "dados": {"title": "Teste"},
            "idempotency_key": REQUEST,
        }
        invoke(*cmd)
        assert server.sent == [(CENTRAL_LIST, {})] * 3 + [(CENTRAL_PREPARE, preview["argumentos"])]


def test_central_actions_cannot_bypass_live_data_contract_or_approval(online):
    server = online(CENTRAL_LIST, CENTRAL_PREPARE, "executar_operacao_da_central")
    fields = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
    server.responses[CENTRAL_LIST] = {"criar_escritorio": {"titulo": "Criar", "campos": fields}}
    cmd = ["operacao", "criar_escritorio", "--chave", REQUEST]
    invoke(*cmd, "--preparar", "--corpo", "{}", expected=2)
    for suffix in [
        [],
        ["--confirmar"],
        ["--aprovacao", APPROVAL, "--preparar"],
        ["--confirmar", "--preparar"],
        ["--preparar", "--filtro", "limit:=2"],
        ["--binario", "--preparar"],
    ]:
        for prefix in [[], ["--dry-run"]]:
            invoke(*prefix, *cmd, "--corpo", '{"id":"ok"}', *suffix, expected=2)
    invoke("descrever", "revogar_ativacao", expected=3)
    invoke("operacao", "revogar_ativacao", expected=3)
    assert all(name == CENTRAL_LIST for name, _ in server.sent)


def test_central_read_only_cannot_discover_or_prepare_actions(online):
    server = online("listar_escritorios_da_central")
    invoke("descrever", "criar_escritorio", expected=3)
    invoke("operacao", "criar_escritorio", expected=3)
    invoke(
        "operacao",
        "criar_escritorio",
        "--corpo",
        "{}",
        "--chave",
        REQUEST,
        "--preparar",
        expected=3,
    )
    assert not server.sent


@pytest.mark.parametrize(
    "args",
    [
        ["tarefas", "listar"],
        ["processos", "listar"],
        ["clientes", "listar"],
        ["prazos", "listar", ACCOUNT],
        ["andamentos", "listar", ACCOUNT],
        ["hoje"],
    ],
)
def test_shortcut_pagination_bounds(offline, args):
    invoke(*args, "--limite", "51", expected=2)
    invoke(*args, "--inicio", "100001", expected=2)
    result = invoke("--dry-run", *args, "--limite", "50", "--inicio", "100000")
    assert result["argumentos"]["offset"] == 100000


def test_plan_and_search_have_distinct_limits(offline):
    invoke("buscar", "termo", "--inicio", "100001", expected=2)
    invoke("buscar", "termo", "--limite", "21", expected=2)
    invoke("tarefas", "planos", "--limite", "101", expected=2)
    assert (
        invoke("--dry-run", "tarefas", "planos", "--limite", "100", "--inicio", "100001")[
            "argumentos"
        ]["limit"]
        == 100
    )


@pytest.mark.parametrize("fmt", ["csv", "ofx"])
def test_statement_preview_prepare_and_confirm_call_specific_tools(tmp_path, online, fmt):
    read = "conferir_extrato_bancario"
    write = "importar_extrato_bancario"
    server = online(read, write)
    file = tmp_path / f"extrato.{fmt}"
    file.write_bytes(b"arquivo privado")
    upload = ["--arquivo", str(file), "--form", f"account_id={ACCOUNT}", "--form", f"format={fmt}"]
    preview = invoke("--dry-run", "operacao", PREVIEW, *upload)
    assert preview["argumentos"]["arquivo"]["content_base64"] == "[privado]"
    assert not server.sent
    invoke("operacao", PREVIEW, *upload)
    commit = [
        "operacao",
        IMPORT,
        *upload,
        "--form",
        "preview_digest=" + "c" * 64,
        "--form",
        "confirm_account_identity:=true",
        "--chave",
        REQUEST,
    ]
    invoke(*commit, "--preparar")
    invoke(*commit, "--confirmar", "--aprovacao", APPROVAL)
    assert [name for name, _ in server.sent] == [read, write, write]
    args, prepared, executed = [data for _, data in server.sent]
    assert args["conta_id"] == ACCOUNT and args["formato"] == fmt
    assert args["arquivo"]["field"] == "file" and args["arquivo"]["filename"] == file.name
    assert base64.b64decode(args["arquivo"]["content_base64"]) == file.read_bytes()
    assert prepared == {
        **args,
        "request_id": REQUEST,
        "preview_digest": "c" * 64,
        "confirmar_identidade_da_conta": True,
    }
    assert executed == {**prepared, "approval_id": APPROVAL}


def test_rejects_invalid_extratos_locally(tmp_path, offline):
    file = tmp_path / "extrato.csv"
    file.write_bytes(b"1")
    link = tmp_path / "link.csv"
    create_link(link, file)
    account = ["--form", f"account_id={ACCOUNT}"]
    upload = ["--arquivo", str(file), *account]
    invoke("operacao", PREVIEW, *account, expected=2)
    invoke("operacao", PREVIEW, *account, "--arquivo", str(link), expected=2)
    invoke("operacao", PREVIEW, *upload, "--confirmar", expected=2)
    invoke("operacao", PREVIEW, *upload, "--corpo", "{}", expected=2)
    invoke("operacao", IMPORT, *upload, "--confirmar", expected=2)
    invoke(
        "operacao",
        IMPORT,
        *upload,
        "--chave",
        REQUEST,
        "--form",
        "preview_digest=" + "a" * 64,
        "--confirmar",
        expected=2,
    )
    file.write_bytes(
        b"a" * (384 * 1024)
    )  # base64 alone fits 512 KiB, but not the actual JSON-RPC call
    assert "512 KiB" in invoke("operacao", PREVIEW, *upload, expected=2)


@pytest.mark.parametrize(
    "dados",
    [
        {"type": "Teste", "client_id": ACCOUNT},
        {
            "type": "Teste",
            "client_id": ACCOUNT,
            "process_category": "judicial",
            "status": "suspended",
        },
        {
            "type": "Teste",
            "client_id": ACCOUNT,
            "process_category": "judicial",
            "competence": "Teste",
        },
    ],
)
def test_projected_process_inputs_rejected_in_all_mcp_paths(dados, online):
    server = online("cadastrar_processo", "processa_write_api", "processa_describe_capability")
    server.responses["processa_describe_capability"] = local_alias("v1.processes.create")
    bad = json.dumps(dados)
    for cmd in [
        ["processos", "criar", "--dados", bad],
        ["operacao", "v1.processes.create", "--corpo", bad],
        [
            "executar",
            "processa_write_api",
            "--campo",
            "operation_id=v1.processes.create",
            "--campo",
            "body:=" + bad,
        ],
        ["api", "executar", "POST", "/api/v1/office/processes", "--corpo", bad],
    ]:
        for prefix in (["--dry-run"], []):
            invoke(*prefix, *cmd, "--chave", REQUEST, "--confirmar", expected=2)
    assert all(n == "processa_describe_capability" for n, _ in server.sent)
    good = {
        "type": "Teste",
        "process_category": "judicial",
        "client_id": ACCOUNT,
        "process_number": CNJ,
    }
    invoke("--dry-run", "processos", "criar", "--dados", json.dumps(good), "--chave", REQUEST)
    invoke(
        "--dry-run",
        "processos",
        "editar",
        ACCOUNT,
        "--dados",
        json.dumps({"expected_updated_at": STAMP, "status": "suspended"}),
        "--chave",
        REQUEST,
        expected=2,
    )


@pytest.mark.parametrize(
    "bad,good",
    [
        (
            {"action": "create_case", "payload": {"title": "Teste", "first_entry": "Texto"}},
            {
                "action": "create_case",
                "payload": {
                    "title": "Teste",
                    "first_entry": "Texto",
                    "funnel_id": ACCOUNT,
                    "contact_id": REQUEST,
                },
            },
        ),
        (
            {"action": "move_case", "case_id": ACCOUNT, "payload": {"stage_id": REQUEST}},
            {
                "action": "move_case",
                "case_id": ACCOUNT,
                "payload": {"stage_id": REQUEST, "expected_updated_at": STAMP},
            },
        ),
        ({"action": "board", "responsible_member_id": ACCOUNT}, {"action": "board"}),
    ],
)
def test_crm_projected_for_tool_and_shortcut(online, bad, good):
    server = online("processa_crm_v1")
    for cmd in (["crm", "acao"], ["executar", "processa_crm_v1"]):
        for prefix in (["--dry-run"], []):
            for record, code in [(bad, 2), (good, 0)]:
                invoke(
                    *prefix,
                    *cmd,
                    "--args",
                    json.dumps({"request": record}),
                    "--chave",
                    REQUEST,
                    "--confirmar",
                    expected=code,
                )
    assert len(server.sent) == 2


@pytest.mark.parametrize(
    "cmd,tool,data",
    [
        (
            ["agenda", "criar"],
            "cadastrar_compromisso",
            {"title": "Teste", "start_at": STAMP, "end_at": STAMP.replace("T10", "T11")},
        ),
        (
            ["agenda", "editar", ACCOUNT],
            "editar_compromisso",
            {"expected_updated_at": STAMP, "title": "Teste"},
        ),
        (
            ["financeiro", "lancar-despesa"],
            "cadastrar_despesa",
            {"request_id": REQUEST, "description": "Despesa", "amount": 12},
        ),
        (
            ["financeiro", "editar-despesa", ACCOUNT],
            "editar_despesa",
            {"expected_updated_at": STAMP, "description": "Exemplo"},
        ),
        (
            ["prazos", "criar"],
            "cadastrar_prazo_manual",
            {
                "request_id": REQUEST,
                "process_id": ACCOUNT,
                "title": "Prazo",
                "publication_at": STAMP,
                "due_date": STAMP.replace("02T", "09T"),
                "internal_due_at": STAMP.replace("02T", "08T"),
                "responsible_member_id": ACCOUNT,
                "manual_reason": "Teste de criação manual de prazo",
            },
        ),
        (["tarefas", "aprovar-plano"], "aprovar_plano_de_tarefas", PLAN),
    ],
)
def test_approval_by_reference_requires_distinct_stages(cmd, tool, data, online):
    server = online(tool)
    invocation = [*cmd, "--dados", json.dumps(data), "--chave", REQUEST]
    for prefix in (["--dry-run"], []):
        invoke(*prefix, *invocation, "--confirmar", expected=2)
        invoke(*prefix, *invocation, "--preparar", "--aprovacao", APPROVAL, expected=2)
    assert not server.sent
    proposal = invoke("--dry-run", *invocation, "--preparar")
    assert proposal["preparar"] and not proposal["executar"]
    invoke(*invocation, "--preparar")
    invoke(*invocation, "--confirmar", "--aprovacao", APPROVAL)
    assert server.sent == [
        (tool, proposal["argumentos"]),
        (tool, {**proposal["argumentos"], "approval_id": APPROVAL}),
    ]


@pytest.mark.parametrize("bad", ["x", "valor com espacos", "x" * 129])
def test_task_and_generic_batch_require_sound_keys(online, bad):
    server = online("cadastrar_tarefa", "processa_submit_batch")
    for prefix in (["--dry-run"], []):
        for cmd in (["tarefas", "criar"], ["executar", "cadastrar_tarefa"]):
            invoke(
                *prefix,
                *cmd,
                "--dados",
                '{"title":"Teste"}',
                "--chave",
                bad,
                "--confirmar",
                expected=2,
            )
        item = {"body": {"title": "Teste"}, "idempotency_key": REQUEST}
        args = {"operation_id": "v1.tasks.create", "items": [item, item]}
        invoke(
            *prefix,
            "executar",
            "processa_submit_batch",
            "--args",
            json.dumps(args),
            "--preparar",
            expected=2,
        )
    assert not server.sent


@pytest.mark.parametrize(
    "name,extra",
    [
        ("processa_list_approvals", {}),
        ("consultar_campos_importados", {"target": "tasks"}),
        ("consultar_painel_de_migracao", {}),
        ("prever_reversao_de_lote", {"target": "tasks", "batch_id": ACCOUNT}),
    ],
)
def test_missing_mcp_pagination_bounds_in_remote_contracts(name, extra, online):
    from copy import deepcopy

    server = online(name)
    bare = deepcopy(server.allowed[name])
    server.allowed[name] = bare
    for key in ("limit", "offset"):
        bare["inputSchema"]["properties"][key] = {"type": "integer"}
    for prefix in (["--dry-run"], []):
        for limit, offset, code in [(0, 0, 2), (101, 0, 2), (1, -1, 2), (1, 0, 0), (100, 1, 0)]:
            invoke(
                *prefix,
                "executar",
                name,
                "--args",
                json.dumps(dict(extra, limit=limit, offset=offset)),
                expected=code,
            )
    assert len(server.sent) == 2


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize(
    "statuses,exit_code",
    [
        (["completed"], 0),
        (["pending"], 0),
        (["invalid"], 1),
        (["completed", "error"], 1),
        (["conflict", "pending"], 1),
        (["needs_review"], 1),
    ],
)
def test_generic_batch_emits_receipt_before_exit(online, statuses, exit_code, raw):
    name = "processa_submit_batch"
    server = online(name)
    payload = {
        "operation_id": "v1.tasks.create",
        "items": [
            {"body": {"title": "Exemplo"}, "idempotency_key": f"exemplo-{i}"}
            for i in range(len(statuses))
        ],
    }
    result = {
        "operation_id": payload["operation_id"],
        "items": [
            {"index": i, "idempotency_key": item["idempotency_key"], "status": statuses[i]}
            for i, item in enumerate(payload["items"])
        ],
        "counts": {status: statuses.count(status) for status in set(statuses)},
    }
    if "pending" in statuses:
        result["items"][statuses.index("pending")]["approval_id"] = APPROVAL
        result["approval_batches"] = [{"approval_ids": [APPROVAL]}]
    server.responses[name] = {"structuredContent": result} if raw else result
    response = CliRunner().invoke(
        entry.cli,
        [
            "--json",
            "executar",
            name,
            "--args",
            json.dumps(payload),
            "--confirmar",
            *(["--bruto"] if raw else []),
        ],
    )
    assert response.exit_code == exit_code
    assert json.loads(response.stdout) == server.responses[name]
    assert len(server.sent) == 1


@pytest.mark.parametrize(
    "wrong", ["idempotency_key", "index", "status", "counts", "operation_id", "items"]
)
def test_generic_batch_rejects_inconsistent_summary(online, wrong):
    name = "processa_submit_batch"
    server = online(name)
    payload = {
        "operation_id": "v1.tasks.create",
        "items": [{"body": {"title": "Teste"}, "idempotency_key": REQUEST}],
    }
    row = {"index": 0, "idempotency_key": REQUEST, "status": "invalid"}
    receipt = {"operation_id": payload["operation_id"], "items": [row], "counts": {"invalid": 1}}
    if wrong in row:
        row[wrong] = None
    else:
        receipt[wrong] = {"completed": 1}
    server.responses[name] = receipt
    invoke("executar", name, "--args", json.dumps(payload), "--confirmar", expected=5)
    assert len(server.sent) == 1


@pytest.mark.parametrize(
    "alias,reason,code",
    [
        ("v1.tasks.create", "Motivo exclusivo de pessoas", 2),
        ("v1.clients.create", "curto", 2),
        ("v1.clients.create", "x" * 2001, 2),
        ("v1.clients.create", "   Pessoas da mesma família   ", 0),
    ],
)
def test_generic_batch_shared_reason(online, alias, reason, code):
    name = "processa_submit_batch"
    server = online(name)
    payload = {
        "operation_id": alias,
        "items": [{"body": {"name": "Exemplo"}, "idempotency_key": REQUEST}],
        "identity_review_reason": reason,
    }
    server.responses[name] = {
        "operation_id": alias,
        "items": [
            {"index": 0, "idempotency_key": REQUEST, "status": "pending", "approval_id": APPROVAL}
        ],
        "approval_batches": [{"approval_ids": [APPROVAL]}],
    }
    cmd = ["executar", name, "--args", json.dumps(payload), "--preparar"]
    sim = invoke("--dry-run", *cmd, expected=code)
    invoke(*cmd, expected=code)
    if code:
        assert not server.sent
    else:
        assert sim["argumentos"] == server.sent[0][1]
        assert server.sent[0][1]["identity_review_reason"] == reason.strip()


@pytest.mark.parametrize(
    "alias,tool,path,extra,body,field,valid",
    [
        (
            "v1.tasks.complete",
            "concluir_tarefa",
            {"task_id": ACCOUNT},
            {"tarefa_id": ACCOUNT},
            {},
            "expected_updated_at",
            STAMP,
        ),
        (
            "v1.tasks.review",
            "revisar_tarefa",
            {"task_id": ACCOUNT},
            {"tarefa_id": ACCOUNT},
            {"status": "approved"},
            "expected_updated_at",
            STAMP,
        ),
        (
            "v1.calendar.update_event",
            "editar_compromisso",
            {"event_id": ACCOUNT},
            {"compromisso_id": ACCOUNT},
            {"title": "Edição"},
            "expected_updated_at",
            STAMP,
        ),
        (
            "v1.processes.save_administrative_profile",
            "atualizar_dossie_administrativo",
            {"process_id": ACCOUNT},
            {"process_id": ACCOUNT, "aprovacao": {"idempotency_key": REQUEST}},
            {"procedure_type": "other"},
            "expected_updated_at",
            STAMP,
        ),
        (
            "v1.tasks.apply_delegation",
            "aplicar_distribuicao_de_tarefas",
            {},
            {},
            {
                "request_id": REQUEST,
                "reason": "Exemplo de distribuição",
                "assignments": [
                    {
                        "task_id": ACCOUNT,
                        "expected_updated_at": STAMP,
                        "responsible_member_id": REQUEST,
                    }
                ],
            },
            "preview_digest",
            "a" * 64,
        ),
    ],
)
def test_mcp_required_revisions(online, alias, tool, path, extra, body, field, valid):
    server = online(tool, "processa_describe_capability", "processa_write_api")
    spec = local_alias(alias)
    server.responses["processa_describe_capability"] = spec
    schema = invoke("api", "descrever", spec["method"], spec["path"])["contrato_mcp"]["requestBody"]
    assert (
        schema["required"] and field in schema["content"]["application/json"]["schema"]["required"]
    )
    key = ["--chave", REQUEST, "--preparar"]
    routes = [v for k, i in path.items() for v in ["--rota", f"{k}={i}"]]
    arg_name = "lote" if field == "preview_digest" else "dados"
    for payload, code in [
        (body, 2),
        ({**body, field: None}, 0 if "aprovacao" in extra else 2),
        ({**body, field: valid}, 0),
    ]:
        raw = {"operation_id": alias, "path_parameters": path, "body": payload}
        named = {**extra, arg_name: payload}
        for cmd in [
            ["operacao", alias, *routes, "--corpo", json.dumps(payload), *key],
            ["executar", "processa_write_api", "--args", json.dumps(raw), *key],
            [
                "executar",
                tool,
                "--args",
                json.dumps(named),
                *(["--confirmar"] if "aprovacao" in extra else key),
            ],
        ]:
            server.sent.clear()
            for prefix in [["--dry-run"], []]:
                invoke(*prefix, *cmd, expected=code)
            assert sum(n != "processa_describe_capability" for n, _ in server.sent) == int(
                code == 0
            )


def test_delegation_preview_does_not_require_a_prior_digest(offline):
    args = {
        "request_id": REQUEST,
        "reason": "Exemplo de distribuição",
        "assignments": [
            {"task_id": ACCOUNT, "expected_updated_at": STAMP, "responsible_member_id": REQUEST}
        ],
    }
    invoke(
        "--dry-run",
        "executar",
        "simular_distribuicao_de_tarefas",
        "--args",
        json.dumps({"lote": args}),
    )
    invoke(
        "--dry-run",
        "tarefas",
        "concluir",
        ACCOUNT,
        "--dados",
        "{}",
        "--chave",
        REQUEST,
        "--preparar",
        expected=2,
    )


JUDICIAL = {
    "process_category": "judicial",
    "type": "Exemplo",
    "client_id": ACCOUNT,
    "process_number": CNJ,
}
ADMINISTRATIVE = {
    "process_category": "administrative",
    "type": "Exemplo",
    "client_id": ACCOUNT,
    "authority_scope": "federal",
    "authority_name": "Exemplo",
}
IMPORTING = {
    **JUDICIAL,
    "migration_batch_id": REQUEST,
    "client_id": None,
    "external_source": "datajuri",
    "external_id": "1",
    "status": "concluded",
}


@pytest.mark.parametrize(
    "body,code",
    [
        (ADMINISTRATIVE, 0),
        (JUDICIAL, 0),
        (IMPORTING, 0),
        ({**IMPORTING, "client_role": "unknown"}, 0),
        ({**IMPORTING, "client_role": "author"}, 2),
        ({**IMPORTING, "external_id": None}, 2),
        ({**IMPORTING, "migration_batch_id": "00000000-0000-0000-0000-000000000000"}, 2),
        ({**JUDICIAL, "process_number": None}, 2),
        ({**JUDICIAL, "process_number": CNJ.replace("-60", "-01")}, 2),
        ({**JUDICIAL, "authority_name": "Exemplo"}, 2),
        ({**JUDICIAL, "opposing_party_id": ACCOUNT}, 2),
        ({**ADMINISTRATIVE, "authority_name": " "}, 2),
        ({**ADMINISTRATIVE, "authority_scope": None}, 2),
        ({**ADMINISTRATIVE, "client_id": None}, 2),
        ({**ADMINISTRATIVE, "court": "Exemplo"}, 2),
        ({**JUDICIAL, "status": "concluded"}, 2),
        ({**JUDICIAL, "status": "concluded", "end_date": "2020-01-01"}, 0),
        (
            {
                **JUDICIAL,
                "status": "cancelled",
                "end_date": "2020-01-01",
                "start_date": "2020-01-02",
            },
            2,
        ),
        ({**JUDICIAL, "status": "active", "end_date": "2020-01-01"}, 2),
        ({**JUDICIAL, "status": "archived", "end_date": "2999-01-01"}, 2),
    ],
)
def test_cross_field_process_creation_all_oauth_routes(online, body, code):
    alias = "v1.processes.create"
    server = online(
        "processa_describe_capability",
        "processa_write_api",
        "cadastrar_processo",
        "processa_list_capabilities",
    )
    server.responses["processa_describe_capability"] = local_alias(alias)
    server.responses["processa_list_capabilities"] = [
        {**local_alias(alias), "ferramentas": ["processa_write_api"]}
    ]
    raw = json.dumps(body)
    for cmd in [
        ["processos", "criar", "--dados", raw],
        ["executar", "cadastrar_processo", "--dados", raw],
        ["operacao", alias, "--corpo", raw],
        [
            "executar",
            "processa_write_api",
            "--args",
            json.dumps({"operation_id": alias, "body": body}),
        ],
        ["api", "executar", "POST", "/api/v1/office/processes", "--corpo", raw],
    ]:
        server.sent.clear()
        for prefix in [["--dry-run"], []]:
            invoke(*prefix, *cmd, "--chave", REQUEST, "--preparar", expected=code)
        assert sum(
            n in {"processa_write_api", "cadastrar_processo"} for n, _ in server.sent
        ) == int(code == 0)


@pytest.mark.parametrize(
    "amount,code",
    [
        ("-10.00", 2),
        ("0.00", 2),
        (0, 2),
        (-10, 2),
        ("1.000", 0),
        (10.01, 0),
        ("10.01", 0),
        ("10000000000000", 2),
        (10000000000000, 2),
        (1.111, 2),
    ],
)
def test_expenses_require_positive_money(online, amount, code):
    alias = "v1.finance.create_expense"
    server = online("cadastrar_despesa", "processa_describe_capability", "processa_write_api")
    server.responses["processa_describe_capability"] = local_alias(alias)
    body = json.dumps({"amount": amount, "description": "Exemplo", "request_id": REQUEST})
    for prefix in [["--dry-run"], []]:
        invoke(
            *prefix,
            "financeiro",
            "lancar-despesa",
            "--dados",
            body,
            "--chave",
            REQUEST,
            "--preparar",
            expected=code,
        )
        invoke(
            *prefix,
            "operacao",
            alias,
            "--corpo",
            body,
            "--chave",
            REQUEST,
            "--preparar",
            expected=code,
        )


@pytest.mark.parametrize(
    "end,code",
    [
        ("2026-01-02T09:00:00-03:00", 2),
        ("2026-01-02T13:00:00Z", 2),
        ("2026-01-02T13:00:01Z", 0),
        ("2026-01-03T00:00:00+12:00", 2),
        ("2026-01-03T00:00:00-03:00", 0),
    ],
)
def test_calendar_compares_absolute_instants(online, end, code):
    alias = "v1.calendar.create_event"
    server = online("cadastrar_compromisso", "processa_describe_capability", "processa_write_api")
    server.responses["processa_describe_capability"] = local_alias(alias)
    body = json.dumps({"start_at": STAMP, "end_at": end, "title": "Exemplo"})
    for prefix in [["--dry-run"], []]:
        invoke(
            *prefix,
            "agenda",
            "criar",
            "--dados",
            body,
            "--chave",
            REQUEST,
            "--preparar",
            expected=code,
        )
        invoke(
            *prefix,
            "operacao",
            alias,
            "--corpo",
            body,
            "--chave",
            REQUEST,
            "--preparar",
            expected=code,
        )


@pytest.mark.parametrize(
    "tool,inputs",
    [
        (
            "parcelar_despesa",
            {
                "dados": {
                    "request_id": REQUEST,
                    "description": "Despesa",
                    "amount": "12.30",
                    "due_date": "2026-03-01",
                    "installment_count": 2,
                }
            },
        ),
        ("restaurar_tarefa_da_lixeira", {"tarefa_id": ACCOUNT, "expected_updated_at": STAMP}),
        ("restaurar_documento_da_lixeira", {"documento_id": ACCOUNT, "expected_updated_at": STAMP}),
        ("restaurar_processo_da_lixeira", {"processo_id": ACCOUNT, "expected_updated_at": STAMP}),
        ("remover_compromisso", {"compromisso_id": ACCOUNT, "revisao": STAMP}),
    ],
)
def test_other_review_only_tools_separate_steps(online, tool, inputs):
    server = online(tool)
    command = ["executar", tool, "--args", json.dumps(inputs), "--chave", REQUEST]
    for prefix in [["--dry-run"], []]:
        invoke(*prefix, *command, "--confirmar", expected=2)
        invoke(*prefix, *command, "--preparar", "--aprovacao", APPROVAL, expected=2)
    assert not server.sent
    proposal = invoke("--dry-run", *command, "--preparar")
    assert proposal["preparar"] and not proposal["executar"]
    invoke(*command, "--preparar")
    invoke(*command, "--confirmar", "--aprovacao", APPROVAL)
    assert server.sent == [
        (tool, proposal["argumentos"]),
        (tool, {**proposal["argumentos"], "approval_id": APPROVAL}),
    ]

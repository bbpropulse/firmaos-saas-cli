"""Exercise the installed MCP transport and the local CLI contracts without network access."""

import json

import httpx
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos.core.contracts import local_alias, local_tool
from cli_anything.firmaos.core.mcp import PROTOCOL, McpClient

UID = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
STAMP = "2026-01-02T10:00:00-03:00"
PERSON = {"name": "Amostra"}
PROCESS = {
    "process_category": "judicial",
    "type": "Amostra",
    "process_number": "0000001-60.2025.8.17.0001",
    "client_id": UID,
}
EXPENSE = {"description": "Amostra", "amount": "10.00", "request_id": UID}
KEY = ["--chave", UID]
CLIENT_CONFLICT = {
    "status": "conflict",
    "code": "duplicate_person",
    "http_status": 409,
    "existing_client_id": OTHER,
}


class Transport:
    endpoint = "https://test.invalid/mcp"

    def __init__(self):
        self.names = set()
        self.calls = []
        self.response = {"structuredContent": {"id": UID}}

    def token(self):
        return "synthetic"

    def client(self, *args, **kwargs):
        return McpClient(self, transport=httpx.MockTransport(self.send))

    def send(self, request):
        message = json.loads(request.content)
        method = message["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL}
        elif method == "tools/list":
            result = {"tools": [{"name": name, **local_tool(name)} for name in sorted(self.names)]}
        else:
            assert method == "tools/call"
            name = message["params"]["name"]
            args = message["params"]["arguments"]
            assert name in self.names
            if name in {"processa_list_capabilities", "processa_describe_capability"}:
                desc = {**local_alias("v1.clients.create"), "ferramentas": ["processa_write_api"]}
                result = {"structuredContent": desc}
            else:
                self.calls.append((name, args))
                result = self.response
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


@pytest.fixture
def mcp(monkeypatch):
    transport = Transport()
    monkeypatch.setattr(entry, "Auth", lambda *_: transport)
    monkeypatch.setattr(entry, "McpClient", transport.client)
    return transport


def invoke(*cmd, expected=0):
    res = CliRunner().invoke(entry.cli, ["--json", *cmd])
    assert res.exit_code == expected, (res.output, res.exception)
    if expected in (0, 1):
        return json.loads(res.stdout)
    return res.output


@pytest.mark.parametrize("channel", ["shortcut", "tool", "raw"])
@pytest.mark.parametrize(
    "tool,shortcut,body,receipt",
    [
        ("cadastrar_cliente", ["clientes", "criar"], PERSON, CLIENT_CONFLICT),
        (
            "cadastrar_processo",
            ["processos", "criar"],
            PROCESS,
            {
                "status": "conflict",
                "http_status": 409,
                "code": "process_cnj_conflict",
                "existing_id": OTHER,
            },
        ),
        (
            "cadastrar_despesa",
            ["financeiro", "lancar-despesa"],
            EXPENSE,
            {"status": "financial_duplicate_changed", "http_status": 409, "candidates": []},
        ),
    ],
)
def test_conflicted_writes_keep_the_receipt_and_exit_nonzero(
    mcp, channel, tool, shortcut, body, receipt
):
    mcp.names.add(tool)
    mcp.response = {
        "structuredContent": receipt,
        "content": [{"type": "text", "text": json.dumps(receipt)}],
    }
    cmd = shortcut if channel == "shortcut" else ["executar", tool]
    extra = ["--aprovacao", OTHER] if tool == "cadastrar_despesa" else []
    if channel == "raw":
        extra.append("--bruto")
    out = invoke(*cmd, "--dados", json.dumps(body), *KEY, "--confirmar", *extra, expected=1)
    assert out == (mcp.response if channel == "raw" else receipt)
    assert len(mcp.calls) == 1


@pytest.mark.parametrize(
    "cmd",
    [
        ["operacao", "v1.clients.create", "--corpo", json.dumps(PERSON)],
        ["api", "executar", "POST", "/api/v1/office/clients", "--corpo", json.dumps(PERSON)],
        [
            "executar",
            "processa_write_api",
            "--args",
            json.dumps({"operation_id": "v1.clients.create", "body": PERSON}),
        ],
        [
            "executar",
            "processa_clients_v1",
            "--args",
            json.dumps({"request": {"action": "create", "payload": PERSON}}),
        ],
    ],
)
def test_conflict_from_text_and_nested_results(mcp, cmd):
    mcp.names.update(
        {
            "processa_describe_capability",
            "processa_list_capabilities",
            "processa_write_api",
            "processa_clients_v1",
        }
    )
    wrapped = {"result": CLIENT_CONFLICT}
    mcp.response = {"content": [{"type": "text", "text": json.dumps(wrapped)}]}
    assert invoke(*cmd, *KEY, "--confirmar", expected=1) == wrapped
    assert len(mcp.calls) == 1


def test_success_and_read_only_records_keep_zero_exit(mcp):
    mcp.names.update({"cadastrar_cliente", "listar_clientes"})
    valid = {"status": "pending", "approval_id": OTHER}
    mcp.response = {"structuredContent": valid}
    assert invoke("clientes", "criar", "--dados", json.dumps(PERSON), *KEY, "--preparar") == valid
    mcp.response = {"structuredContent": CLIENT_CONFLICT}
    assert invoke("clientes", "listar") == CLIENT_CONFLICT


PAYMENT = {"amount": "10.00", "request_id": UID, "account_id": OTHER, "expected_updated_at": STAMP}
REVERSAL = {
    "reason": "Correção de lançamento de teste após revisão",
    "request_id": UID,
    "expected_updated_at": STAMP,
}


@pytest.mark.parametrize(
    "name,data",
    [
        ("registrar_pagamento_de_despesa", {"despesa_id": UID, "dados": PAYMENT}),
        (
            "estornar_pagamento_de_despesa",
            {"despesa_id": UID, "pagamento_id": OTHER, "dados": REVERSAL},
        ),
        ("registrar_recebimento_de_honorario", {"dados": {**PAYMENT, "fee_id": UID}}),
        ("estornar_recebimento_de_honorario", {"recebimento_id": UID, "dados": REVERSAL}),
        (
            "alterar_papel_do_integrante",
            {
                "integrante_id": OTHER,
                "papel": "viewer",
                "revisao_esperada": STAMP,
                "idempotency_key": UID,
            },
        ),
        (
            "revogar_convite_ou_acesso",
            {
                "integrante_id": OTHER,
                "situacao_esperada": "invited",
                "revisao_esperada": STAMP,
                "idempotency_key": UID,
            },
        ),
        (
            "gerar_resumo_ia_do_processo",
            {"processo_id": UID, "request_id": OTHER, "idempotency_key": UID},
        ),
    ],
)
def test_implicit_proposals_need_approval_for_execution(mcp, name, data):
    mcp.names.add(name)
    cmd = ["executar", name, "--args", json.dumps(data)]
    for flags in ([], ["--dry-run"]):
        assert "--preparar" in invoke(*flags, *cmd, "--confirmar", expected=2)
        invoke(*flags, *cmd, "--preparar", "--aprovacao", OTHER, expected=2)
        invoke(*flags, *cmd, "--confirmar", "--aprovacao", "invalid", expected=2)
    for flags in ([], ["--preparar"]):
        proposal = invoke("--dry-run", *cmd, *flags)
        assert proposal["preparar"] and not proposal["executar"]
        assert proposal["argumentos"] == data
    approve = ["--confirmar", "--aprovacao", OTHER]
    confirmed = invoke("--dry-run", *cmd, *approve)
    assert confirmed["executar"] and not confirmed["preparar"]
    assert not mcp.calls
    invoke(*cmd, "--preparar")
    invoke(*cmd, *approve)
    assert mcp.calls == [(name, data), (name, {**data, "approval_id": OTHER})]


ADMIN = {
    "process_category": "administrative",
    "type": "Amostra",
    "client_id": UID,
    "authority_scope": "federal",
    "authority_name": "Exemplo",
}


def grouped(tool, action, payload=None):
    request = {"action": action}
    if payload is not None:
        request["payload"] = payload
    return ["executar", tool, "--args", json.dumps({"request": request})]


@pytest.mark.parametrize(
    "body",
    [
        {k: v for k, v in PROCESS.items() if k != "process_number"},
        {k: v for k, v in ADMIN.items() if k != "authority_name"},
        {k: v for k, v in ADMIN.items() if k != "client_id"},
        {**ADMIN, "status": "concluded"},
        {**ADMIN, "status": "active", "end_date": "2025-01-01"},
        {**ADMIN, "court": "Exemplo"},
    ],
)
def test_grouped_processes_use_direct_business_rules(mcp, body):
    name = "processa_processes_v1"
    mcp.names.add(name)
    for prefix in ([], ["--dry-run"]):
        for flag in ("--preparar", "--confirmar"):
            invoke(*prefix, *grouped(name, "create", body), *KEY, flag, expected=2)
    assert not mcp.calls
    invoke(*grouped(name, "create", ADMIN), *KEY, "--confirmar")
    assert mcp.calls[0][1]["request"]["payload"] == ADMIN


@pytest.mark.parametrize(
    "name,write_action,body,read_action",
    [
        ("processa_processes_v1", "create", PROCESS, "list"),
        ("processa_clients_v1", "create", PERSON, "list"),
        ("processa_tasks_v1", "create", {"title": "Teste"}, "list"),
        (
            "processa_crm_v1",
            "create_case",
            {"title": "Teste", "first_entry": "Exemplo", "contact_id": UID, "funnel_id": OTHER},
            "pipelines",
        ),
    ],
)
def test_grouped_actions_require_keys_only_for_writes(mcp, name, write_action, body, read_action):
    mcp.names.add(name)
    write = grouped(name, write_action, body)
    read = grouped(name, read_action)
    for prefix in ([], ["--dry-run"]):
        for flag in ("--preparar", "--confirmar"):
            assert "--chave" in invoke(*prefix, *write, flag, expected=2)
            invoke(*prefix, *write, "--chave", "x", flag, expected=2)
    assert not mcp.calls
    for flag in ("--preparar", "--confirmar"):
        preview = invoke("--dry-run", *write, *KEY, flag)
        invoke(*write, *KEY, flag)
        assert mcp.calls[-1] == (name, preview["argumentos"])
    mcp.response = {"structuredContent": {"result": []}}
    assert not invoke("--dry-run", *read)["executar"]
    assert invoke(*read) == []
    assert "idempotency_key" not in mcp.calls[-1][1]


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("value", [None, {}, [], False, "", " \t "])
@pytest.mark.parametrize("mode", ["structured", "text"])
def test_wrapped_write_result_must_be_meaningful(mcp, raw, value, mode):
    name = "cadastrar_tarefa"
    mcp.names.add(name)
    wrapped = {"result": value}
    mcp.response = (
        {"structuredContent": wrapped}
        if mode == "structured"
        else {"content": [{"type": "text", "text": json.dumps(wrapped)}]}
    )
    flags = ["--bruto"] if raw else []
    output = invoke(
        "tarefas",
        "criar",
        "--dados",
        '{"title":"Exemplo"}',
        *KEY,
        "--confirmar",
        *flags,
        expected=5,
    )
    assert "incerto" in output and "mesma chave" in output and len(mcp.calls) == 1


@pytest.mark.parametrize("raw", [False, True])
def test_wrapped_success_preserves_response(mcp, raw):
    mcp.names.add("cadastrar_tarefa")
    value = {"result": {"id": UID}}
    mcp.response = {"structuredContent": value}
    flags = ["--bruto"] if raw else []
    out = invoke("tarefas", "criar", "--dados", '{"title":"Exemplo"}', *KEY, "--confirmar", *flags)
    assert out == (mcp.response if raw else value)

import json

import click
import httpx
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos.core.mcp import PROTOCOL, Failure, McpClient, unwrap
from cli_anything.firmaos.core.parameters import fields, read_json


class Cred:
    endpoint = "https://cli.invalid/mcp"
    access = "one"
    count = 0

    def token(self, *, rejected=None):
        if rejected:
            assert rejected == self.access
            self.count += 1
            self.access = "two"
        return self.access


def fake(handler):
    def send(request):
        assert request.headers["MCP-Protocol-Version"] == PROTOCOL
        data = json.loads(request.content)
        if data["method"] == "notifications/initialized":
            return httpx.Response(202)
        if data["method"] == "initialize":
            return ok(data, {"protocolVersion": PROTOCOL})
        return handler(data, request)

    return McpClient(Cred(), transport=httpx.MockTransport(send))


def ok(d, result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": d["id"], "result": result})


def test_pages_and_refresh():
    def respond(d, r):
        if r.headers["Authorization"] == "Bearer one":
            return httpx.Response(401)
        if not d["params"]:
            return ok(d, {"tools": [{"name": "a"}], "nextCursor": "next"})
        assert d["params"] == {"cursor": "next"}
        return ok(d, {"tools": [{"name": "b"}]})

    client = fake(respond)
    assert list(client.tools()) == ["a", "b"]
    assert client.auth.count == 1
    with pytest.raises(Failure, match="indisponível"):
        client.describe("c")


def test_stalled_cursor():
    client = fake(lambda d, r: ok(d, {"tools": [], "nextCursor": "same"}))
    with pytest.raises(Failure, match="Paginação"):
        client.tools()


def test_stream_result():
    def send(d, r):
        update = {"method": "notifications/progress", "params": {"progress": 10}}
        final = {"jsonrpc": "2.0", "id": d["id"], "result": {"structuredContent": {"n": 3}}}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream; charset=utf-8"},
            text="".join("data: " + json.dumps(x) + "\n\n" for x in [update, final]),
        )

    events = []
    assert fake(send).call("demo", {}, progress=events.append) == {"n": 3}
    assert events == [{"progress": 10}]


@pytest.mark.parametrize("status", [403, 401, 413, 429, 500, 307])
def test_rejected_response(status):
    requests = []

    def send(d, r):
        requests.append(r.url)
        return httpx.Response(status, headers={"Location": "https://not-the-server.invalid/"})

    with pytest.raises(Failure):
        fake(send).call("demo", {})
    assert len(requests) == (2 if status == 401 else 1)
    assert all(r.host == "cli.invalid" for r in requests)


def test_no_retry_on_uncertain_outcome():
    requests = []

    def send(d, r):
        requests.append(r)
        raise httpx.ReadTimeout("timeout")

    with pytest.raises(Failure, match="mesma chave"):
        fake(send).call("write", {})
    assert len(requests) == 1


def test_output_formats():
    assert unwrap({"content": [{"type": "text", "text": '{"id":2}'}]}) == {"id": 2}
    assert unwrap({"content": [{"type": "text", "text": "[]"}]}) == []
    assert unwrap({"structuredContent": {"result": [1, 2]}}) == [1, 2]
    with pytest.raises(Failure) as failure:
        unwrap({"isError": True, "content": [{"type": "text", "text": "Recusado Bearer segredo"}]})
    assert "segredo" not in str(failure.value)


def test_wrong_correlation():
    with pytest.raises(Failure, match="outra chamada"):
        fake(lambda d, r: ok({"id": "errado"}, {})).call("demo", {})


def test_inputs(tmp_path):
    path = tmp_path / "dados.json"
    path.write_text('{"x":false}', encoding="utf-8")
    assert fields(["z:=2", "q=0001", "w:=null", "raw=abc=123"], read_json("@" + str(path))) == {
        "x": False,
        "z": 2,
        "q": "0001",
        "w": None,
        "raw": "abc=123",
    }
    with pytest.raises(click.UsageError):
        fields(["z=abc", "z=def"])


@pytest.mark.parametrize(
    "raw", ['{"x":1,"x":2}', "NaN", "[]", "1", "non-json", "Infinity", '{"x":1e999}']
)
def test_reject_input(raw):
    with pytest.raises(click.UsageError):
        read_json(raw, obj=True)


def test_no_implicit_confirmation(monkeypatch):
    results = []

    def send(d, r):
        if d["method"] == "tools/list":
            return ok(
                d,
                {
                    "tools": [
                        {
                            "name": "cadastrar_tarefa",
                            "inputSchema": {
                                "properties": {
                                    "dados": {},
                                    "confirm": {},
                                    "prepare": {},
                                    "idempotency_key": {},
                                },
                                "required": ["dados", "idempotency_key"],
                            },
                            "annotations": {"readOnlyHint": False},
                        }
                    ]
                },
            )
        results.append(d["params"])
        return ok(d, {"structuredContent": {"ok": True}})

    monkeypatch.setattr(entry, "McpClient", lambda *a, **k: fake(send))
    invoke = lambda args: CliRunner().invoke(
        entry.cli, ["--json", "tarefas", "criar", "--dados", '{"title":"teste"}', *args]
    )
    assert invoke(["--confirmar"]).exit_code != 0
    assert invoke(["--chave", "exemplo1"]).exit_code != 0
    assert invoke(["--chave", "exemplo1", "--preparar", "--confirmar"]).exit_code != 0
    assert not results
    assert invoke(["--chave", "exemplo1", "--preparar"]).exit_code == 0
    assert invoke(["--chave", "exemplo1", "--confirmar"]).exit_code == 0
    assert [r["arguments"]["prepare"] for r in results] == [True, False]
    assert all(r["arguments"]["idempotency_key"] == "exemplo1" for r in results)


def test_read_command(monkeypatch):
    def send(d, r):
        if d["method"] == "tools/list":
            return ok(
                d,
                {
                    "tools": [
                        {
                            "name": "listar_processos",
                            "inputSchema": {},
                            "annotations": {"readOnlyHint": True},
                        }
                    ]
                },
            )
        assert d["params"]["arguments"] == {"q": "IP", "categoria": "judicial", "limit": 2}
        return ok(d, {"structuredContent": {"total": 10}})

    monkeypatch.setattr(entry, "McpClient", lambda *a, **k: fake(send))
    result = CliRunner().invoke(
        entry.cli,
        [
            "--json",
            "processos",
            "listar",
            "--busca",
            "IP",
            "--limite",
            "2",
            "-c",
            "categoria=judicial",
        ],
    )
    assert result.exit_code == 0 and json.loads(result.stdout)["total"] == 10


@pytest.mark.parametrize(
    "method,tool",
    [
        ("GET", "processa_read_api"),
        ("POST", "processa_write_api"),
        ("DELETE", "processa_delete_api"),
    ],
)
def test_generic(monkeypatch, method, tool):
    def send(d, r):
        if d["method"] == "tools/list":
            return ok(d, {"tools": [{"name": "processa_describe_capability"}, {"name": tool}]})
        p = d["params"]
        if p["name"] == "processa_describe_capability":
            return ok(
                d,
                {
                    "structuredContent": {
                        "method": method,
                        "mutating": method != "GET",
                        "ferramentas": [tool],
                    }
                },
            )
        assert p["name"] == tool
        assert p["arguments"]["query"] == {"a": 1}
        return ok(d, {"structuredContent": {"ok": True}})

    monkeypatch.setattr(entry, "McpClient", lambda *a, **k: fake(send))
    args = ["--json", "operacao", "v1.x.y", "--filtro", "a:=1"] + (
        [] if method == "GET" else ["--chave", "12345678", "--confirmar"]
    )
    assert CliRunner().invoke(entry.cli, args).exit_code == 0


@pytest.mark.parametrize(
    "reply",
    [
        {"error": None},
        {"error": {"message": ["valor privado"]}},
        {"result": {"tools": [{}]}},
        {"result": {"tools": [{"name": []}]}},
        {"result": {"tools": [{"name": "x", "inputSchema": {"properties": None}}]}},
        {
            "result": {
                "tools": [
                    {
                        "name": "processa_list_approvals",
                        "inputSchema": {"properties": {"limit": {"minimum": "x"}}},
                    }
                ]
            }
        },
        {"result": {"tools": [], "nextCursor": ["valor privado"]}},
        {"result": {"tools": [{"name": "valor privado", "description": 41}]}},
    ],
)
def test_invalid_rpc_is_a_structured_error(monkeypatch, capsys, reply):
    client = fake(lambda d, _: httpx.Response(200, json={"jsonrpc": "2.0", "id": d["id"], **reply}))
    monkeypatch.setattr(entry, "McpClient", lambda *_a, **_kw: client)
    assert entry.run(["--json", "ferramentas"]) == 5
    output = capsys.readouterr()
    assert not output.out
    assert json.loads(output.err)["codigo"] == 5
    assert "valor privado" not in output.err


@pytest.mark.parametrize("bad", [None, ["texto"], [{"type": "text"}]])
def test_invalid_tool_content_cannot_be_read_as_success(bad):
    with pytest.raises(Failure) as error:
        unwrap({"content": bad})
    assert error.value.exit_code == 5


def test_mcp_gateway_limits_leave_full_catalog_intact(monkeypatch):
    name = "processa_list_approvals"
    spec = {
        "name": name,
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}, "offset": {"type": "integer"}},
        },
        "annotations": {"readOnlyHint": True},
    }

    def factory(*args, **kwargs):
        def respond(d, r):
            assert d["method"] == "tools/list"
            return ok(d, {"tools": [spec]})

        return fake(respond)

    monkeypatch.setattr(entry, "McpClient", factory)

    def call(*args):
        return CliRunner().invoke(entry.cli, ["--json", *args])

    assert json.loads(call("ferramentas", "--completo").output) == [spec]
    local = json.loads(call("descrever", name).output)["inputSchema"]["properties"]
    assert local["limit"] == {"minimum": 1, "maximum": 100, "type": "integer"}
    assert local["offset"]["minimum"] == 0
    assert call("executar", name, "--campo", "limit:=101").exit_code == 2


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"content": []},
        {"structuredContent": {}},
        {"structuredContent": "resposta privada"},
        {"content": None},
        {"content": [{}]},
        {"content": [{"type": "text", "text": ""}]},
        {"content": [{"type": "text", "text": "null"}]},
        {"content": [{"type": "image", "data": 3}]},
        {"content": [], "isError": "false"},
    ],
)
def test_malformed_write_results_are_uncertain_even_raw(monkeypatch, capsys, bad, raw):
    from cli_anything.firmaos.core.contracts import local_tool

    calls = []
    name = "cadastrar_tarefa"

    def send(d, _):
        if d["method"] == "tools/list":
            return ok(d, {"tools": [{"name": name, **local_tool(name)}]})
        calls.append(d["params"])
        return ok(d, bad)

    monkeypatch.setattr(entry, "McpClient", lambda *a, **kw: fake(send))
    result = entry.run(
        [
            "--json",
            "tarefas",
            "criar",
            "--dados",
            '{"title":"Teste"}',
            "--chave",
            "exemplo-01",
            "--confirmar",
            *(["--bruto"] if raw else []),
        ]
    )
    assert result == 5
    capture = capsys.readouterr()
    assert not capture.out and "resposta privada" not in capture.err
    error = json.loads(capture.err)
    assert error["codigo"] == 5 and "incerto" in error["erro"] and "mesma chave" in error["erro"]
    assert len(calls) == 1 and calls[0]["name"] == name


def test_valid_empty_query_and_raw_reply_are_preserved():
    assert fake(lambda d, r: ok(d, {"content": []})).call("listar_tarefas", {}) == []
    response = {"structuredContent": {"result": [{"id": 3}]}}
    assert fake(lambda d, r: ok(d, response)).call("cadastrar_tarefa", {}, raw=True) == response
    with pytest.raises(Failure) as err:
        fake(
            lambda d, r: ok(d, {"content": [{"type": "text", "text": "Recusado"}], "isError": True})
        ).call("cadastrar_tarefa", {}, raw=True)
    assert err.value.exit_code == 4


@pytest.mark.parametrize(
    "cmd,reply",
    [
        (["operacoes"], {"result": [{}]}),
        (
            ["operacoes", "--completo"],
            {"result": [{"alias": "v1.x", "ferramentas": [{}], "efeito": "consulta"}]},
        ),
        (["operacoes"], {"result": [{"alias": "v1.x", "ferramentas": [], "efeito": None}]}),
        (
            [
                "operacao",
                "v1.tasks.create",
                "--corpo",
                '{"title":"Teste"}',
                "--chave",
                "exemplo-01",
                "--preparar",
            ],
            {"alias": "v1.tasks.create", "path": "/api/v1/office/tasks"},
        ),
        (["descrever", "v1.tasks.create"], {"mutating": 1, "method": "POST"}),
        (
            ["executar", "processa_describe_capability", "--campo", "operation_id=v1.tasks.list"],
            {"method": None},
        ),
        (["executar", "processa_list_capabilities", "--bruto"], {"result": [{}]}),
        (
            ["api", "executar", "GET", "/api/v1/office/tasks"],
            {"result": [{"method": "GET", "path": "/api/v1/office/tasks"}]},
        ),
    ],
)
def test_incomplete_operation_metadata_has_structured_error(monkeypatch, capsys, cmd, reply):
    from cli_anything.firmaos.core.contracts import local_tool

    calls = []

    def send(d, _):
        if d["method"] == "tools/list":
            return ok(
                d,
                {
                    "tools": [
                        {"name": name, **local_tool(name)}
                        for name in (
                            "processa_describe_capability",
                            "processa_list_capabilities",
                            "processa_write_api",
                        )
                    ]
                },
            )
        calls.append(d["params"]["name"])
        return ok(
            d, {"structuredContent": reply, "content": [{"type": "text", "text": "campo privado"}]}
        )

    monkeypatch.setattr(entry, "McpClient", lambda *a, **kw: fake(send))
    assert entry.run(["--json", *cmd]) == 5
    capture = capsys.readouterr()
    assert (
        json.loads(capture.err)["codigo"] == 5
        and not capture.out
        and "campo privado" not in capture.err
    )
    assert calls in [["processa_describe_capability"], ["processa_list_capabilities"]]

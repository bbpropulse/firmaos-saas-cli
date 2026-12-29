"""Private exports must be complete and bound to the requested resource."""

import base64
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from click.testing import CliRunner
from file_permissions import is_private

from cli_anything.firmaos import firmaos_cli as main


def uid():
    return str(uuid4())


VERSION, PACKAGE, COMPONENT = uid(), uid(), uid()
REF = {
    **{key: uid() for key in ("case_id", "conversation_id", "channel_id")},
    "service_id": "previdencia",
}
CONTENT = b"%PDF-1.7\n" + b"x" * 65536 + b"\n%%EOF"
INFO = {"byte_size": len(CONTENT), "sha256": hashlib.sha256(CONTENT).hexdigest()}
DOC = {"version_id": VERSION, "mime_type": "application/pdf", "filename": "original.pdf"}
PART = {"component_id": COMPONENT, "package_id": PACKAGE, "mime_type": "application/pdf"}
RECEIPT = {
    "id": VERSION,
    "published_at": "2026-01-20T15:00:00Z",
    "expires_at": "2026-02-20T15:00:00Z",
    "size_bytes": 1200,
    "sha256": "a" * 64,
    "manifest_sha256": "b" * 64,
    "source_commit": "c" * 40,
}


@pytest.fixture
def cli(tmp_path, monkeypatch):
    path = tmp_path / "entrega"

    def run(handler, *args, code=0):
        client = SimpleNamespace(call=handler, close=lambda: None)
        monkeypatch.setattr(main, "McpClient", lambda *a, **k: client)
        res = CliRunner().invoke(main.cli, ["--json", *args, "--saida", str(path)])
        assert res.exit_code == code, (res.output, res.exception)
        if code:
            assert not path.exists()
        elif "--dry-run" not in args:
            assert is_private(path)
            meta = json.loads(res.stdout)
            assert meta["bytes"] == path.stat().st_size
            assert meta["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        return res.stdout

    return run, path


def crm(component):
    return [
        "crm",
        *(
            ["baixar-componente", PACKAGE, COMPONENT]
            if component
            else ["baixar-documento", VERSION]
        ),
        "--vinculo",
        json.dumps(REF),
    ]


def mock_crm(component, patch=None):
    offsets = []

    def handler(name, args):
        if name == "consultar_checklist_crm":
            assert not component and args == {"vinculo": REF}
            return {**REF, "items": [{**DOC, **INFO, "available": True}]}
        if name == "consultar_pacote_crm":
            assert component and args == {"consulta": {**REF, "package_id": PACKAGE}}
            return {**REF, "current": {"package_id": PACKAGE, "components": [{**PART, **INFO}]}}
        if component:
            assert name == "baixar_componente_pacote_crm"
            args = args["consulta"]
            assert args["package_id"] == PACKAGE and args["component_id"] == COMPONENT
        else:
            assert name == "baixar_documento_crm" and args["version_id"] == VERSION
        start = args["offset"]
        end = start + args["length"]
        assert start == len(offsets) * 65536 and end <= len(CONTENT)
        offsets.append(start)
        return {
            **INFO,
            **(PART if component else DOC),
            "offset": start,
            "next_offset": end if end < len(CONTENT) else None,
            "content_base64": base64.b64encode(CONTENT[start:end]).decode(),
            **(patch if start and patch else {}),
        }

    return handler


@pytest.mark.parametrize("component", [True, False])
def test_reassemble(cli, component):
    run, path = cli
    run(mock_crm(component), *crm(component))
    assert path.read_bytes() == CONTENT


@pytest.mark.parametrize(
    "component,patch",
    [
        (False, {"version_id": uid()}),
        (False, {"filename": "substituido.pdf"}),
        (False, {"offset": 0}),
        (False, {"byte_size": 1}),
        (False, {"content_base64": "!"}),
        (True, {"component_id": uid()}),
        (True, {"package_id": uid()}),
        (True, {"next_offset": 1}),
        (True, {"mime_type": "text/plain"}),
        (True, {"sha256": "0" * 64}),
        (True, {"content_base64": base64.b64encode(b"x" * (len(CONTENT) - 65536)).decode()}),
    ],
)
def test_invalid_last_block(cli, component, patch):
    run, _ = cli
    run(mock_crm(component, patch), *crm(component), code=4)


@pytest.mark.parametrize("component", [True, False])
def test_wrong_binding(cli, component):
    run, _ = cli

    def handler(name, args):
        return {**mock_crm(component)(name, args), "case_id": uid()}

    run(handler, *crm(component), code=4)


def test_report(cli):
    run, path = cli
    rows = [{"record_id": uid(), "fields": {"Nome": "ação"}} for _ in range(102)]

    def fetch(name, args):
        assert name == "consultar_campos_importados" and args["limit"] == 100
        i = args["offset"]
        return {"total": 102, "items": rows[i : i + 100], "next_offset": 100 if not i else None}

    meta = run(fetch, "exportar", "campos-importados", "tasks", "--campo", "Nome")
    assert json.loads(meta)["total"] == 102 and "ação" not in meta
    assert json.loads(path.read_bytes()) == {
        "filters": {"target": "tasks", "field_name": "Nome"},
        "records": rows,
    }


@pytest.mark.parametrize(
    "patch",
    [
        {"items": [{"record_id": VERSION}]},
        {"next_offset": 1},
        {"total": 3},
        {"items": []},
        {"items": [{"record_id": uid()}, {"record_id": uid()}]},
        {"offset": 0},
        {"next_offset": False},
    ],
)
def test_invalid_page(cli, patch):
    run, _ = cli

    def fetch(name, args):
        if not args["offset"]:
            return {"total": 2, "items": [{"record_id": VERSION}], "next_offset": 1}
        return {"total": 2, "items": [{"record_id": uid()}], "next_offset": None, **patch}

    run(fetch, "exportar", "campos-importados", "processes", code=4)


@pytest.mark.parametrize("invalid", [True, False])
def test_text(cli, invalid):
    run, path = cli
    original = "  Texto privado.\r\nInformação.\n"

    def read(name, args):
        assert name == "consultar_transcricao_da_reuniao" and args == {"reuniao_id": VERSION}
        return {"id": uid() if invalid else VERSION, "text": original}

    meta = run(read, "exportar", "transcricao", VERSION, code=4 if invalid else 0)
    if not invalid:
        assert path.read_bytes() == original.encode() and "Texto" not in meta


@pytest.mark.parametrize(
    "patch",
    [{}, {"id": uid()}, {"published_at": None}, {"manifest_sha256": "f"}, {"size_bytes": -1}],
)
def test_receipt(cli, patch):
    run, path = cli

    def read(name, args):
        assert name == "consultar_exportacoes_escritorio" and args == {"request_id": VERSION}
        return {"requests": [{**RECEIPT, **patch}], "pagina_privada_de_download": "privado"}

    meta = run(read, "exportar", "recibo-saida", VERSION, code=4 if patch else 0)
    if not patch:
        text = path.read_text()
        assert "privado" not in meta + text
        assert all(str(value) in text for value in RECEIPT.values())


@pytest.mark.parametrize(
    "args",
    [
        crm(True),
        crm(False),
        ["exportar", "campos-importados", "tasks"],
        ["exportar", "transcricao", VERSION],
        ["exportar", "recibo-saida", VERSION],
    ],
)
def test_preview(cli, args):
    run, path = cli
    assert json.loads(run(None, "--dry-run", *args))["permissoes_verificadas"] is False
    assert not path.exists()


def test_no_overwrite(cli):
    _, path = cli
    path.write_bytes(b"original")
    result = CliRunner().invoke(main.cli, [*crm(False), "--saida", str(path)])
    assert result.exit_code == 2 and path.read_bytes() == b"original"


def pipeline_csv(rows):
    from cli_anything.firmaos.crm_csv import PIPELINE

    return (
        ";".join(PIPELINE)
        + "\r\n"
        + (VERSION + ";1;Ação;E03;Etapa;Ganho;40;time;José;Serviço;UTC\r\n") * rows
    )


@pytest.mark.parametrize(("offset", "rows", "cursor"), [(0, 2, 2), (2, 1, None), (4, 0, None)])
def test_pipeline_page(cli, tmp_path, offset, rows, cursor):
    run, path = cli
    query = {
        "stage": "E03",
        "offset": offset,
        "limit": 2,
        "board_view": "Pós-venda",
        "with_activities": True,
    }
    original = tmp_path / "filtros.json"
    original.write_text(json.dumps(query))
    csv = pipeline_csv(rows)

    def execute(name, args):
        assert name == "exportar_funil_crm" and args == {"consulta": query}
        return {"csv": csv, "total": 3}

    result = json.loads(run(execute, "exportar", "funil-crm", "--consulta", "@" + str(original)))
    assert (
        result["exportados"] == rows and result["total"] == 3 and result["proximo_offset"] == cursor
    )
    assert path.read_bytes() == csv.encode("utf-8-sig")
    assert original.read_text() == json.dumps(query)
    assert "José" not in str(result)


@pytest.mark.parametrize(
    "response",
    [
        {"total": True, "csv": pipeline_csv(1)},
        {"total": 1, "csv": ""},
        {"total": 1, "csv": pipeline_csv(0)},
        {"total": 0, "csv": pipeline_csv(1)},
        {"total": 0, "csv": "<html>"},
    ],
)
def test_invalid_pipeline(cli, response):
    run, _ = cli
    run(lambda *args: response, "exportar", "funil-crm", code=4)


@pytest.mark.parametrize(
    "query",
    [
        '{"case_id":"' + VERSION + '"}',
        '{"offset":1.0}',
        '{"limit":201}',
        '{"limit":false}',
        '{"created_from":"2026-12-01","created_to":"2026-10-30"}',
    ],
)
def test_pipeline_preview_validates(cli, query):
    run, _ = cli
    run(None, "--dry-run", "exportar", "funil-crm", "--consulta", query, code=2)


def test_mcp_pipeline_csv(cli):
    run, path = cli
    body = pipeline_csv(1)

    def execute(name, args):
        assert name == "exportar_funil_crm" and args == {"consulta": {"offset": 3}}
        return {"csv": body, "total": 4}

    run(execute, "executar", "exportar_funil_crm", "--args", '{"consulta":{"offset":3}}')
    assert path.read_bytes() == body.encode("utf-8-sig")


@pytest.mark.parametrize("opts", [["--bruto"], ["--confirmar"], ["--preparar"]])
def test_mcp_pipeline_output_options(cli, opts):
    run, _ = cli
    run(None, "executar", "exportar_funil_crm", "--args", '{"consulta":{}}', *opts, code=2)

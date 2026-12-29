"""Manifest uploads validate the whole JSONL before requesting a link."""

import hashlib
import json
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from click.testing import CliRunner
from file_permissions import set_access

from cli_anything.firmaos import firmaos_cli
from cli_anything.firmaos import history_upload as upload

OFFICE = str(uuid4())
MIGRATION = str(uuid4())
TICKET = "fmos_private_" + "a" * 100 + "=="
LINK = "https://app.firmaos.com.br/mcp/historico#" + urlencode(
    {"office": OFFICE, "request": TICKET}
)
ROW = {
    "kind": "movement",
    "external_id": "001",
    "process_id": str(uuid4()),
    "event_date": "2020-07-21T00:00:00-03:00",
    "title": "Teste sigiloso",
}
RAW = (json.dumps(ROW) + "\r\n").encode()
META = {
    "office_id": OFFICE,
    "migration_id": MIGRATION,
    "upload_url": LINK,
    "source_system": "Escritório exemplo",
}
LOCAL = {
    "file_sha256": hashlib.sha256(RAW).hexdigest(),
    "total_rows": 1,
    "total_batches": 1,
    "movement_count": 1,
    "publication_count": 0,
}
PLAN = {
    "source_system": META["source_system"],
    "office_id": OFFICE,
    "migration_id": MIGRATION,
    "root_sha256": "a" * 64,
    "total_rows": 1,
    "movement_count": 1,
    "publication_count": 0,
    "total_batches": 1,
}


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "teste.jsonl"
    path.write_bytes(RAW)
    return path


def invoke(source, *args, dry=False):
    options = ["--dry-run"] if dry else []
    result = CliRunner().invoke(
        firmaos_cli.cli, ["--json", *options, "historico", "enviar", str(source), *args]
    )
    assert TICKET not in result.output and ROW["title"] not in result.output
    return result


@pytest.mark.parametrize(
    "bad",
    [
        LINK.replace("app.", "test."),
        LINK + "#x",
        LINK + "&office=" + OFFICE,
        LINK.replace("historico", "atestar"),
        LINK.replace("#", "?"),
    ],
)
def test_reject_other_origin_or_link_purpose(bad):
    with pytest.raises(Exception, match="link de histórico original"):
        upload._link(bad)


def test_read_private_metadata(tmp_path):
    target = tmp_path / "link"
    target.write_text(json.dumps(META, ensure_ascii=False))
    set_access(target, 0o600)
    assert upload._link(upload._read_link(target), OFFICE) == (
        OFFICE,
        TICKET,
        MIGRATION,
        META["source_system"],
    )
    set_access(target, 0o644)
    with pytest.raises(Exception, match="0600"):
        upload._read_link(target)


@pytest.mark.parametrize(
    "data",
    [
        RAW + RAW,
        RAW + b"null",
        RAW + b"\xff",
        RAW + b'{"x":0,"x":1}',
        b"",
        RAW + json.dumps({**ROW, "process_id": "invalido", "external_id": "002"}).encode(),
    ],
)
def test_reject_bad_file_before_network(source, data):
    source.write_bytes(data)
    result = invoke(source, "--origem", "Exemplo", dry=True)
    assert result.exit_code == 2, result.exception


def test_private_session_and_consent_required(source):
    preview = invoke(source, dry=True)
    assert preview.exit_code == 0, preview.exception
    assert json.loads(preview.stdout)["file_sha256"] == LOCAL["file_sha256"]
    assert invoke(source, "--origem", "Teste").exit_code == 2


@pytest.mark.parametrize(
    "change",
    [
        {"office_id": str(uuid4())},
        {"migration_id": str(uuid4())},
        {"root_sha256": "bad"},
        {"total_rows": 0},
        {"source_system": "outra"},
        {"total_batches": 2},
        {"movement_count": False},
    ],
)
def test_validate_manifest(change):
    with pytest.raises(upload.Failure, match="divergente"):
        upload._receipt(
            httpx.Response(
                200, json={"file_sha256": LOCAL["file_sha256"], "plan": {**PLAN, **change}}
            ),
            LOCAL,
            OFFICE,
            MIGRATION,
            META["source_system"],
        )


@pytest.mark.parametrize("status", [200, 403, 409, 429, 302])
def test_exact_bytes_ticket_and_receipt(source, tmp_path, monkeypatch, status):
    from cli_anything.firmaos import native_session

    monkeypatch.setattr(native_session, "read_session", lambda _: "sintetico")
    captured = []

    def put(req):
        assert str(req.url) == upload._URL and req.method == "PUT"
        assert req.headers["content-type"] == "application/x-ndjson"
        assert req.headers["x-office-id"] == OFFICE and req.headers["x-migration-ticket"] == TICKET
        assert req.headers["authorization"] == "Bearer sintetico" and req.content == RAW
        captured.append(req.method)
        return httpx.Response(
            status, json={"file_sha256": LOCAL["file_sha256"], "plan": PLAN, "extra": TICKET}
        )

    def client(**kw):
        assert not kw["follow_redirects"] and not kw["trust_env"]
        return httpx.Client(transport=httpx.MockTransport(put), **kw)

    monkeypatch.setattr(
        upload,
        "httpx",
        SimpleNamespace(Client=client, HTTPError=httpx.HTTPError, Timeout=httpx.Timeout),
    )
    path = tmp_path / "link"
    path.write_text(json.dumps(META))
    set_access(path, 0o600)
    args = ("--sessao", "dummy", "--confirmar", "--link-arquivo", str(path))
    assert invoke(source, *args, "--escritorio", str(uuid4())).exit_code == 2
    assert not captured
    result = invoke(source, *args)
    assert captured == ["PUT"]
    if status == 200:
        assert json.loads(result.stdout)["estado"] == "aguardando_revisao"
    else:
        assert result.exit_code in [3, 4] and str(status) in result.output


def _wire(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()


@pytest.mark.parametrize("extra", [0, 1])
def test_canonical_history_limit_before_requesting_link(source, monkeypatch, extra):
    from cli_anything.firmaos import native_session

    def unexpected_session(*args):
        pytest.fail("Sessão solicitada antes de validar as linhas")

    monkeypatch.setattr(native_session, "read_session", unexpected_session)
    # Reference form from HistoricalRow.model_dump_json(): UTC, full UUID, defaults,
    # trimmed strings and no null source_author. The limit applies after normalization.
    row = {
        **ROW,
        "external_id": "002",
        "event_date": "2020-07-20T23:30:00.1-03:00",
        "process_id": "a" * 32,
        "source_author": None,
        "title": "  Título  ",
    }
    canonical = {
        **ROW,
        "external_id": "002",
        "event_date": "2020-07-21T02:30:00.100000Z",
        "process_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "title": "Título",
        "event_type": "other",
        "description": "",
    }
    size = 8 * 1024 * 1024 - 4096 - len(_wire(canonical)) + extra
    description = "á" * (size // 2) + "x" * (size % 2)
    raw = _wire({**row, "description": description}) + b"\n"
    assert len(raw) < 8 * 1024 * 1024
    source.write_bytes(RAW + raw)
    result = invoke(source, "--origem", "Teste", dry=True)
    if extra:
        assert result.exit_code == 2 and "linha 2" in result.output
        actual = invoke(source, "--origem", "Teste", "--sessao", "dummy", "--confirmar")
        assert actual.exit_code == 2 and "linha 2" in actual.output
    else:
        assert result.exit_code == 0 and json.loads(result.stdout)["total_batches"] == 2


def test_receipt_incorrect_number_of_pages_with_valid_row_count():
    plan = {**PLAN, "movement_count": 2, "total_rows": 2, "total_batches": 2}
    local = {**LOCAL, "movement_count": 2, "total_rows": 2, "total_batches": 1}
    with pytest.raises(upload.Failure, match="divergente"):
        upload._receipt(
            httpx.Response(200, json={"file_sha256": LOCAL["file_sha256"], "plan": plan}),
            local,
            OFFICE,
            MIGRATION,
            META["source_system"],
        )

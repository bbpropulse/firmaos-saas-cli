"""Regression checks for the 1.5 native session. No real token or transport."""

import json
import re
from uuid import uuid4

import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos import native, native_originals
from cli_anything.firmaos.native_validation import catalog

OFFICE, ID, CLIENT, PROCESS = (str(uuid4()) for _ in range(4))
BASE = "/api/v1/office/"
STAMP = "2026-12-20T10:00:00-03:00"
NOTE = {"title": "Revisar", "content": "Ficha de teste", "client_id": CLIENT}


@pytest.fixture
def session(monkeypatch):
    reads = []

    def token(_):
        reads.append(True)
        return "synthetic"

    monkeypatch.setattr(native.native_session, "read_session", token)
    return reads


def invoke(route, body, *, dry=False, output=None, method="POST"):
    path = route if route.startswith("/") else BASE + route
    args = ["--json"]
    if dry:
        args.append("--dry-run")
    args += ["api", "executar", method, path, "--sessao", "sintetica", "--confirmar"]
    if path.startswith(BASE):
        args += ["--escritorio", OFFICE]
    for key in re.findall(r"{(\w+)}", path):
        args += ["--rota", f"{key}=" + ("exemplo" if key == "slug" else ID)]
    args += ["--corpo", json.dumps(body)]
    if output:
        args += ["--saida", str(output)]
    return CliRunner().invoke(entry.cli, args)


def rejected(session, httpx_mock, route, body, **kwargs):
    for dry in (True, False):
        result = invoke(route, body, dry=dry, **kwargs)
        assert result.exit_code == 2, (result.output, result.exception)
    assert not session and not httpx_mock.get_requests()


@pytest.mark.parametrize(
    "route, body",
    [
        ("clients", {"name": "Cadastro", "telefone": "11999999999"}),
        ("clients", {"name": "Cadastro", "observacoes": "Texto"}),
        ("notes", {**NOTE, "processo_id": PROCESS}),
        ("crm/cases/{case_id}/entries", {"content": "Texto", "tipo": "note"}),
    ],
)
def test_session_rejects_ignored_fields(session, httpx_mock, route, body):
    rejected(session, httpx_mock, route, body)
    assert "additionalProperties" not in catalog()["schemas"]["ClientCreate"]


@pytest.mark.parametrize(
    "method, route, body",
    [
        ("POST", "clients", {"name": "Cadastro", "phone": "11999999999", "notes": "Texto"}),
        ("PUT", "workspace/preferences", {"extras": {"tema": {"filtros": ["a", "b"]}}}),
    ],
)
def test_known_keys_and_free_maps_reach_transport(session, httpx_mock, method, route, body):
    assert invoke(route, body, method=method, dry=True).exit_code == 0
    httpx_mock.add_response(json={"id": ID})
    result = invoke(route, body, method=method)
    assert result.exit_code == 0, result.output
    assert json.loads(httpx_mock.get_request().content) == body


def note_receipt(**updates):
    data = dict(
        NOTE,
        id=ID,
        user_id=OFFICE,
        process_id=None,
        created_at=STAMP,
        updated_at=STAMP,
        note_type="general",
        is_pinned=False,
    )
    return {**data, **updates}


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "kind",
    [
        "html",
        "empty",
        "partial",
        "object",
        "null",
        "no-content",
        "bad-id",
        "wrong-client",
        "wrong-process",
        "changed",
        "bad-time",
        "missing",
        "broken",
    ],
)
def test_note_needs_confirmation_before_success(session, httpx_mock, tmp_path, save, kind):
    dest = tmp_path / "note.json"
    data = note_receipt()
    if kind == "bad-id":
        data["id"] = "invalid"
    if kind == "wrong-client":
        data["client_id"] = ID
    if kind == "wrong-process":
        data["process_id"] = PROCESS
    if kind == "changed":
        data["content"] = "SEGREDO"
    if kind == "bad-time":
        data["updated_at"] = "hoje"
    if kind == "missing":
        del data["user_id"]
    raw = {
        "html": b"<html>SEGREDO</html>",
        "empty": b"",
        "object": b"{}",
        "null": b"null",
        "no-content": b"",
        "broken": b'{"title":',
    }.get(kind, json.dumps(data).encode())
    status = {"no-content": 204, "partial": 206}.get(kind, 201)
    headers = {"Content-Type": "text/html" if kind == "html" else "application/json"}
    httpx_mock.add_response(status_code=status, content=raw, headers=headers)
    result = invoke("notes", NOTE, output=dest if save else None)
    assert result.exit_code == 5, (result.output, result.exception)
    assert "incerto" in result.output and "antes de repetir" in result.output
    assert "SEGREDO" not in result.output and not dest.exists()
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize(
    "link",
    [{"client_id": CLIENT}, {"process_id": PROCESS}, {"client_id": CLIENT, "process_id": PROCESS}],
)
def test_valid_note_preserves_links_and_unicode(session, httpx_mock, tmp_path, save, link):
    body = {"title": " Revisar ", "content": "ç" * 20000, **link}
    dest = tmp_path / "note.json"
    data = note_receipt(content=body["content"], **link)
    raw = json.dumps(data).encode()
    httpx_mock.add_response(
        status_code=201, headers={"Content-Type": "application/json"}, content=raw
    )
    assert invoke("notes", body, dry=True).exit_code == 0
    result = invoke("notes", body, output=dest if save else None)
    assert result.exit_code == 0, (result.output, result.exception)
    if save:
        assert dest.read_bytes() == raw and json.loads(result.stdout)["bytes"] == len(raw)
    else:
        assert json.loads(result.stdout) == data


GED = "documents/uploads/prepare"
PORTAL = "/api/v1/hosted-client-portal/{slug}/document-request-items/{item_id}/uploads/prepare"
EXPENSES = "finance/hosted-expenses"


@pytest.mark.parametrize(
    "route,name",
    [
        (GED, "pasta/anexo.pdf"),
        (GED, r"pasta\anexo.pdf"),
        (GED, "   "),
        (GED, "anexo.exe"),
        (GED, "anexo\x00.pdf"),
        (PORTAL, "anexo.docx"),
        (PORTAL, "pasta/anexo.pdf"),
        (PORTAL, "anexo.zip"),
        (PORTAL, "anexo\n.pdf"),
    ],
)
def test_invalid_upload_name(session, httpx_mock, tmp_path, route, name):
    target = tmp_path / "reserva"
    rejected(session, httpx_mock, route, {"filename": name}, output=target)
    assert not target.exists()


@pytest.mark.parametrize(
    "route,requested,returned,source,stored,ok",
    [
        (GED, None, CLIENT, "ata.pdf", "ata.pdf", False),
        (GED, CLIENT, "no-client", "ata.pdf", "ata.pdf", False),
        (GED, CLIENT, ID, "ata.pdf", "ata.pdf", False),
        (GED, None, "no-client", "ata.pdf", "outra.pdf", False),
        (PORTAL, None, CLIENT, "ata.pdf", "outra.pdf", False),
        (PORTAL, None, "no-client", "ata.pdf", "ata.pdf", False),
        (GED, None, "no-client", "ata.pdf", "ata.pdf", True),
        (GED, CLIENT, CLIENT, "Ata do Juízo.PDF", "Ata-do-Ju-zo.pdf", True),
        (GED, None, "no-client", "Anexo 01.docx", "Anexo-01.docx", True),
        (PORTAL, None, CLIENT, "Foto 01.jpeg", "Foto-01.jpeg", True),
        (PORTAL, None, CLIENT, "Foto 02.PNG", "Foto-02.PNG", True),
        (PORTAL, None, CLIENT, "Ata de reunião.PDF", "Ata-de-reuni-o.pdf", True),
    ],
)
def test_signed_reply_must_match_request(
    session, httpx_mock, tmp_path, route, requested, returned, source, stored, ok
):
    body = {"filename": source}
    if requested:
        body["client_id"] = requested
    target = tmp_path / "reserva"
    key = f"{OFFICE}/office/{returned}/{ID}/input/{stored}"
    data = {
        "bucket": "documents",
        "upload_id": ID,
        "storage_path": key,
        "expires_in": 900,
        "max_file_size_bytes": 52428800,
        "upload_url": f"https://{native_originals._HOST}/storage/v1/object/upload/sign/documents/{key}?token=SEGREDO",
    }
    if route == GED:
        data["upload_method"] = "PUT"
    httpx_mock.add_response(status_code=201, json=data)
    assert invoke(route, body, dry=True, output=target).exit_code == 0
    result = invoke(route, body, output=target)
    assert "SEGREDO" not in result.output
    if ok:
        assert result.exit_code == 0, result.output
        assert json.loads(target.read_bytes()) == data
    else:
        assert result.exit_code == 4 and not target.exists()


@pytest.mark.parametrize(
    "method,route,base",
    [
        ("POST", EXPENSES, {"description": "Custa", "request_id": ID}),
        (
            "POST",
            EXPENSES + "/installments",
            {
                "description": "Custa",
                "request_id": ID,
                "due_date": "2026-12-20",
                "installment_count": 2,
            },
        ),
        ("PATCH", EXPENSES + "/{expense_id}", {"expected_updated_at": STAMP}),
        (
            "POST",
            EXPENSES + "/{expense_id}/payments",
            {"expected_updated_at": STAMP, "account_id": ID, "request_id": ID},
        ),
        (
            "POST",
            "fee-payments",
            {"expected_updated_at": STAMP, "account_id": ID, "request_id": ID, "fee_id": ID},
        ),
    ],
)
def test_native_money_rules(session, httpx_mock, method, route, base):
    for amount in ("0", 0, "-1.00", -1, "0.001", 0.001):
        rejected(session, httpx_mock, route, {**base, "amount": amount}, method=method)
    for amount in ("12.50", 12.5):
        body = {**base, "amount": amount}
        httpx_mock.add_response(json={"id": ID})
        assert invoke(route, body, dry=True, method=method).exit_code == 0
        result = invoke(route, body, method=method)
        assert result.exit_code == 0, result.output
        assert json.loads(httpx_mock.get_requests()[-1].content) == body


@pytest.mark.parametrize(
    "method,route,body",
    [
        ("POST", "clients", {"name": "Teste", "birth_date": "2099-01-01"}),
        ("POST", "clients", {"name": "Teste", "phone": "1234"}),
        ("POST", "notes", {"title": "Título", "content": "Texto"}),
        ("POST", "notes", {**NOTE, "content": "a" * 20001}),
        ("POST", "notes", {**NOTE, "content": " "}),
        ("PUT", "notes/{note_id}", {"expected_updated_at": STAMP, "content": "a" * 20001}),
        ("POST", "tasks", {"title": "Tarefa", "start_at": STAMP, "due_at": "2026-12-20T11:00:00Z"}),
        (
            "PUT",
            "tasks/{task_id}",
            {"expected_updated_at": STAMP, "start_at": STAMP, "due_at": "2026-12-20T11:00:00Z"},
        ),
        (
            "POST",
            "calendar/events",
            {
                "title": "Evento",
                "all_day": True,
                "start_at": STAMP,
                "end_at": "2026-12-21T03:00:00Z",
            },
        ),
        (
            "PUT",
            "calendar/events/{event_id}",
            {"all_day": True, "end_at": STAMP, "expected_updated_at": STAMP},
        ),
        ("PATCH", EXPENSES + "/{expense_id}", {"expected_updated_at": STAMP}),
        ("POST", "fee-payments", {"amount": 1, "fee_id": ID}),
    ],
)
def test_incompatible_business_data_never_sent(session, httpx_mock, method, route, body):
    rejected(session, httpx_mock, route, body, method=method)


@pytest.mark.parametrize(
    "method,route,body",
    [
        (
            "POST",
            "clients",
            {"name": "Teste", "birth_date": "1999-01-01", "phone": "(11) 99999-9999"},
        ),
        ("PUT", "notes/{note_id}", {"expected_updated_at": STAMP, "content": "a" * 20000}),
        ("POST", "tasks", {"title": "Tarefa", "start_at": STAMP, "due_at": "2026-12-20T13:00:00Z"}),
        ("PUT", "tasks/{task_id}", {"expected_updated_at": STAMP, "due_at": STAMP}),
        (
            "POST",
            "calendar/events",
            {
                "title": "Evento",
                "all_day": True,
                "start_at": "2026-12-20T00:00:00-03:00",
                "end_at": "2026-12-21T03:00:00Z",
            },
        ),
    ],
)
def test_compatible_business_data_unchanged(session, httpx_mock, method, route, body):
    httpx_mock.add_response(json={"id": ID})
    preview = invoke(route, body, dry=True, method=method)
    assert preview.exit_code == 0, preview.output
    result = invoke(route, body, method=method)
    assert result.exit_code == 0, result.output
    assert json.loads(httpx_mock.get_request().content) == body

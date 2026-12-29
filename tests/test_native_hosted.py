"""Hosted session regression cases. All inputs and HTTP replies are synthetic."""

import json
import re
from uuid import uuid4

import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos import native, native_originals, native_receipts
from cli_anything.firmaos.native_validation import accepts_session_key

OFFICE, ID, CLIENT = (str(uuid4()) for _ in range(3))
BASE = "/api/v1/office/"
STAMP = "2026-12-20T10:00:00-03:00"


def call(*args, dry=False):
    return CliRunner().invoke(entry.cli, ["--json", *(["--dry-run"] if dry else []), "api", *args])


def request(method, path, body=None):
    target = path if path.startswith("/api/") else BASE + path
    options = ["executar", method, target, "--sessao", "sintetica"]
    if target.startswith(BASE):
        options += ["--escritorio", OFFICE]
    for name in re.findall(r"{(\w+)}", target):
        value = "exemplo" if name == "slug" else ID
        options += ["--rota", name + "=" + value]
    if method != "GET":
        options.append("--confirmar")
    if body is not None:
        options += ["--corpo", json.dumps(body)]
    return options


@pytest.fixture
def session(monkeypatch):
    reads = []

    def session(_):
        reads.append(True)
        return "synthetic"

    monkeypatch.setattr(native.native_session, "read_session", session)
    return reads


def blocked(args, session, httpx_mock):
    for dry in (True, False):
        result = call(*args, dry=dry)
        assert result.exit_code == 2, (args, result.output, result.exception)
    assert not session and not httpx_mock.get_requests()
    return result.output


def test_session_key_requires_consumed_header(session, httpx_mock):
    accepted = []
    for k, v in native.catalog()["operations"].items():
        method, path = k.split(" ", 1)
        if accepts_session_key(method, path):
            accepted.append(path)
            assert any(
                p["in"] == "header" and p["name"] == "Idempotency-Key" for p in v["parameters"]
            )
    assert len(accepted) == 4
    args = request(
        "POST", "notes", {"title": "Lembrete", "content": "Conteúdo", "client_id": CLIENT}
    )
    for _ in range(2):
        assert "--chave" in blocked([*args, "--chave", ID], session, httpx_mock)
    preview = json.loads(call(*args, dry=True).stdout)
    assert not preview["aceita_chave"] and not preview["chave_informada"]
    httpx_mock.add_response(
        status_code=201,
        json={
            "id": ID,
            "user_id": OFFICE,
            "client_id": CLIENT,
            "process_id": None,
            "title": "Lembrete",
            "content": "Conteúdo",
            "note_type": "general",
            "is_pinned": False,
            "created_at": STAMP,
            "updated_at": STAMP,
        },
    )
    assert call(*args).exit_code == 0
    assert "Idempotency-Key" not in httpx_mock.get_requests()[-1].headers
    args = request("POST", "tasks", {"title": "Conferir"}) + ["--chave", ID]
    preview = json.loads(call(*args, dry=True).stdout)
    assert preview["aceita_chave"] and preview["chave_informada"]
    for _ in range(2):
        httpx_mock.add_response(status_code=201, json={"id": ID})
        assert call(*args).exit_code == 0
        assert httpx_mock.get_requests()[-1].headers["Idempotency-Key"] == ID


@pytest.mark.parametrize(
    ("method", "path", "body", "query"),
    [
        ("POST", "tasks/{task_id}/complete", {}, False),
        ("POST", "tasks/{task_id}/review", {"status": "approved"}, False),
        ("PUT", "calendar/events/{event_id}", {"title": "Teste"}, False),
        ("DELETE", "calendar/events/{event_id}", None, True),
        ("PUT", "crm/cases/{case_id}", {"title": "Teste"}, False),
        ("PUT", "crm/cases/{case_id}/move", {"stage_id": ID}, False),
        ("DELETE", "processes/{process_id}", None, True),
        ("POST", "processes/{process_id}/restore", None, True),
        ("PUT", "notes/{note_id}", {"content": "Teste"}, False),
        ("DELETE", "notes/{note_id}", None, True),
        ("PUT", "fees/{fee_id}", {"description": "Teste"}, False),
        ("DELETE", "fees/{fee_id}", {"reason": "Teste"}, True),
        ("PUT", "tags/{tag_id}", {"color": "#339944"}, False),
        ("DELETE", "tags/{tag_id}", None, True),
    ],
)
def test_hosted_revisions(method, path, body, query, session, httpx_mock):
    without = request(method, path, body)
    if path.endswith("/complete"):
        blocked(request(method, path), session, httpx_mock)
    assert "expected_updated_at" in blocked(without, session, httpx_mock)

    def args(stamp):
        if query:
            return [*without, "--filtro", "expected_updated_at=" + stamp]
        return request(method, path, {**body, "expected_updated_at": stamp})

    blocked(args("2026-12-20T10:00:00"), session, httpx_mock)
    if not query:
        blocked(args(None), session, httpx_mock)
    assert call(*args(STAMP), dry=True).exit_code == 0
    assert not session
    httpx_mock.add_response(json={"ok": True})
    sent = call(*args(STAMP))
    assert sent.exit_code == 0, sent.output
    actual = httpx_mock.get_requests()[-1]
    assert (actual.url.params if query else json.loads(actual.content))[
        "expected_updated_at"
    ] == STAMP


@pytest.mark.parametrize(
    ("method", "path", "body", "extra"),
    [
        ("POST", "processes", {"type": "Teste"}, []),
        (
            "PUT",
            "processes/{process_id}",
            {"notes": "Teste", "expected_updated_at": STAMP, "responsible_member_id": CLIENT},
            [],
        ),
        ("POST", "crm/cases", {"title": "Teste", "first_entry": "Teste"}, []),
        ("POST", "crm/contacts", {"name": "Contato", "source": "manual"}, []),
        ("POST", "tasks", {"title": "Teste", "is_private": True}, []),
        ("GET", "tasks", None, ["--filtro", "team_id=" + ID]),
        (
            "POST",
            "calendar/events",
            {
                "title": "Teste",
                "start_at": STAMP,
                "end_at": "2026-12-20T14:00:00Z",
                "event_type": "audiencia",
            },
            [],
        ),
        (
            "POST",
            "calendar/events",
            {"title": "Teste", "start_at": STAMP, "end_at": "2026-12-20T12:00:00Z"},
            [],
        ),
    ],
)
def test_session_refuses_incompatible_hosted_inputs(method, path, body, extra, session, httpx_mock):
    blocked([*request(method, path, body), *extra], session, httpx_mock)


def test_contact_required_but_pipeline_only_required_in_oauth(session, httpx_mock):
    route = BASE + "crm/cases"
    spec = json.loads(call("descrever", "POST", route).stdout)

    def required(contract):
        return contract["requestBody"]["content"]["application/json"]["schema"]["required"]

    assert "contact_id" in required(spec) and "funnel_id" not in required(spec)
    assert "funnel_id" in required(spec["contrato_mcp"])
    data = {"title": "Teste", "first_entry": "Teste", "contact_id": ID}
    args = ["executar", "POST", route, "--chave", "office-task-01", "--preparar", "--corpo"]
    assert "funnel_id" in call(*args, json.dumps(data), dry=True).output
    assert call(*request("POST", route, data), dry=True).exit_code == 0
    assert call(*args, json.dumps({**data, "funnel_id": CLIENT}), dry=True).exit_code == 0
    assert not session and not httpx_mock.get_requests()


@pytest.mark.parametrize("mode", ["html", "empty", "partial", "missing", "invalid", "range", "ok"])
@pytest.mark.parametrize("route", sorted(native_receipts.RECEIPTS))
def test_private_replies_require_complete_confirmation(mode, route, tmp_path, session, httpx_mock):
    destination = tmp_path / "recibo.json"
    ticket = route.endswith("/ticket")
    body = None if ticket else {"filename": "documento.pdf"}
    if not ticket and route.startswith(BASE):
        body["client_id"] = CLIENT
    args = [*request("POST", route, body), "--saida", str(destination)]
    status = 200 if ticket else 201
    secret = "fmos_delivery_" + "f" * 43
    if ticket:
        data = {"ticket": secret}
    else:
        key = f"{OFFICE}/office/{CLIENT}/{ID}/input/documento.pdf"
        data = {
            "upload_id": ID,
            "storage_path": key,
            "bucket": "documents",
            "max_file_size_bytes": 50 * 1024 * 1024,
            "expires_in": 900,
            "upload_url": f"https://{native_originals._HOST}/storage/v1/object/upload/sign/documents/{key}?token={secret}",
        }
        if route.startswith(BASE):
            data["upload_method"] = "PUT"
    if mode == "invalid":
        if ticket:
            data["ticket"] = "errado"
        else:
            data["upload_url"] = "https://example.invalid/" + secret
    if mode == "missing":
        data = {}
    raw = json.dumps(data).encode()
    if mode == "html":
        raw = b"<html></html>"
    if mode == "empty":
        raw = b""
    if mode == "partial":
        status = 206
    headers = {"content-type": "text/html" if mode == "html" else "application/json"}
    if mode == "range":
        headers["content-range"] = "bytes 1-10/20"
    httpx_mock.add_response(status_code=status, content=raw, headers=headers)
    result = call(*args)
    assert secret not in result.output
    if mode == "ok":
        assert result.exit_code == 0, result.output
        assert destination.read_bytes() == raw
    else:
        assert result.exit_code == 4, (result.output, result.exception)
        assert not destination.exists()


@pytest.mark.parametrize(
    "conflict", ["duplicate_person", "client_identity_review_required", "unknown"]
)
def test_client_conflicts_are_actionable_without_exposing_details(conflict, session, httpx_mock):
    detail = {
        "code": conflict,
        "message": "PRIVADO",
        "existing_client_id": ID,
        "preview": {"preview_token": "TOKEN", "candidates": [{"name": "SIGILO"}]},
    }
    httpx_mock.add_response(status_code=409, json={"detail": detail})
    result = call(*request("POST", "clients", {"name": "Teste"}))
    assert result.exit_code == 4
    assert all(value not in result.output for value in ("PRIVADO", ID, "TOKEN", "SIGILO"))
    if conflict == "unknown":
        assert "HTTP 409" in result.output and conflict not in result.output
    else:
        assert conflict in result.output
        assert ("identity-review" if conflict.startswith("client") else "CPF") in result.output


def test_binary_flag_removed_only_from_native_requests():
    helptext = " ".join(call("executar", "--help").output.split())
    assert "--binario" not in helptext
    assert all(
        name in helptext for name in ("--arquivo", "transferir", "ged enviar", "historico enviar")
    )
    assert (
        call(*request("POST", "tasks", {"title": "T"}), "--binario", "dummy", dry=True).exit_code
        == 2
    )

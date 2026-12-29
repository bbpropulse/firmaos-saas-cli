import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from click.testing import CliRunner
from file_permissions import is_private, set_access

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos import native

PATH = "/api/v1/office/tasks"
TASK_BODY = ["--corpo", '{"title":"Teste"}']
OFFICE = str(uuid4())
SESSION = "eyJhbGciOiJub25lIn0.eyJleHAiOjQxMDI0NDQ4MDAsInN1YiI6InRlc3QifQ.sig"


def invoke(*args):
    return CliRunner().invoke(entry.cli, ["--json", *args])


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "local.session"
    path.write_text(SESSION)
    set_access(path, 0o600)
    return ["--sessao", str(path), "--escritorio", OFFICE]


def test_saas_contract():
    catalog = native.catalog()["operations"]
    assert len(catalog) > 700
    assert "GET " + PATH in catalog
    assert not any("/internal/" in k or "private-vault" in k or "auth-hooks" in k for k in catalog)
    for key in catalog:
        method, path = key.split()
        spec = native.definition(method, path)
        assert isinstance(native._models(spec), dict)
    res = invoke("api", "descrever", "POST", PATH)
    assert res.exit_code == 0 and json.loads(res.stdout)["requestBody"]
    assert "judicial_secret" in native.clean({"judicial_secret": True})
    assert native.clean({"judicial_secret": True, "setup_ticket": "token"}) == {
        "judicial_secret": True,
        "setup_ticket": "[privado]",
    }


@pytest.mark.parametrize(
    "path",
    [
        "https://other.invalid/api/v1/office/tasks",
        "/mcp",
        "/api/v1/office/../me",
        "/api/v1/office//tasks",
        "/api/v1/unknown",
        PATH + "?a=1",
    ],
)
def test_only_manifest(path):
    assert invoke("--dry-run", "api", "executar", "GET", path).exit_code == 2


@pytest.mark.parametrize(
    "segment",
    [
        "..",
        "%2f",
        "hello:a",
        "//other.invalid",
        "?secret=3",
        "a#fragment",
        "../../auth",
        "a\\b",
        "",
    ],
)
def test_reject_path_segments(segment):
    assert (
        invoke(
            "--dry-run",
            "api",
            "executar",
            "GET",
            PATH + "/{task_id}",
            "--rota",
            "task_id=" + segment,
        ).exit_code
        == 2
    )


def test_secret_and_write_guards(httpx_mock, session):
    command = ["api", "executar", "POST", PATH, *session]
    assert invoke(*command).exit_code == 2
    assert invoke(*command, "--confirmar", "--corpo", '{"api_key":"test"}').exit_code == 2
    assert not httpx_mock.get_requests()


def test_private_file_before_network(httpx_mock, session, tmp_path):
    path = tmp_path / "conflict"
    path.write_bytes(b"keep")
    result = invoke("api", "executar", "POST", PATH, *session, "--confirmar", "--saida", str(path))
    assert result.exit_code != 0 and path.read_bytes() == b"keep"
    assert not httpx_mock.get_requests()


def test_real_http_request_format(httpx_mock, session):
    httpx_mock.add_response(
        url=native.ORIGIN + PATH + "?limit=5",
        method="GET",
        match_headers={"X-Office-ID": OFFICE, "Authorization": "Bearer " + SESSION},
        json={"tasks": [], "access_token": "private"},
    )
    res = invoke("api", "executar", "GET", PATH, *session, "--filtro", "limit:=5")
    assert res.exit_code == 0 and json.loads(res.stdout) == {
        "tasks": [],
        "access_token": "[privado]",
    }


def test_native_binary(httpx_mock, session, tmp_path):
    target = tmp_path / "result"
    httpx_mock.add_response(content=b"%PDF-1.7\n", headers={"Content-Type": "application/pdf"})
    result = invoke("api", "executar", "GET", PATH, *session, "--saida", str(target))
    assert result.exit_code == 0 and target.read_bytes() == b"%PDF-1.7\n"
    assert json.loads(result.stdout)["bytes"] == target.stat().st_size
    assert is_private(target)


def test_redirect_not_followed(httpx_mock, session, tmp_path):
    target = tmp_path / "failed"
    httpx_mock.add_response(status_code=302, headers={"Location": "https://other.invalid/auth"})
    res = invoke("api", "executar", "GET", PATH, *session, "--saida", str(target))
    assert res.exit_code == 4 and len(httpx_mock.get_requests()) == 1 and not target.exists()


def test_mcp_dispatch_and_tenant_guard(monkeypatch):
    calls = []

    class Client:
        def __init__(self, *a, **kw):
            pass

        def call(self, tool, args):
            calls.append(tool)
            if tool == "consultar_escritorio_atual":
                return {"escritorio_id": OFFICE}
            if tool == "processa_list_capabilities":
                return [
                    {
                        "alias": "v1.tasks.list",
                        "method": "GET",
                        "mutating": False,
                        "path": PATH,
                        "ferramentas": ["processa_read_api"],
                    }
                ]
            assert tool == "processa_read_api" and args["operation_id"] == "v1.tasks.list"
            return {"tasks": []}

        def close(self):
            pass

    monkeypatch.setattr(entry, "McpClient", Client)
    command = ["api", "executar", "GET", PATH, "--escritorio"]
    res = invoke(*command, str(uuid4()))
    assert res.exit_code == 3 and calls == ["consultar_escritorio_atual"]
    assert invoke(*command, OFFICE).exit_code == 0 and calls[-1] == "processa_read_api"
    assert invoke(*["api", "executar", "GET", "/api/v1/dashboard/stats"]).exit_code == 3


@pytest.mark.parametrize(
    "prefix,suffix",
    [("fmos_mcp_", "/mcp"), ("fmos_platform_", "/mcp/plataforma"), ("fmos_pmt_", "/portal/mcp")],
)
def test_personal_credential_scoped(tmp_path, prefix, suffix):
    path = tmp_path / "cred"
    path.write_text(prefix + "a" * 43)
    set_access(path, 0o600)
    assert native.Personal(path).endpoint == native.ORIGIN + suffix
    set_access(path, 0o644)
    with pytest.raises(ValueError):
        native.Personal(path)


def test_resume_incomplete_team_invitation(tmp_path):
    target = tmp_path / "nao-salvar"
    args = ["--dry-run", "api", "entrar", "equipe", "--saida", str(target), "--retomar-ativacao"]
    assert invoke(*args).exit_code == 2
    result = invoke(*args, "--aceitar-convite")
    assert result.exit_code == 0 and json.loads(result.output)["simulacao"]
    assert not target.exists()


AUDIT = "/api/v1/office/operations/audit/export"
AUDIT_DATES = ["--filtro", "date_from=2026-12-01", "--filtro", "date_to=2026-12-19"]
PDF = "/api/v1/office/finance/payment-receipts/{nature}/{payment_id}/pdf"
CENTRAL = "/api/v1/platform/offices/activation-manual-link/issue"
SNAPSHOT = "2026-12-19T12:00:00+00:00"
CSV = (
    b"id,actor_name,action,entity_type,created_at\r\n"
    b'abc,"Fulano, Teste",teste,office,2026-12-01\r\n'
)


def test_owner_secret_guard_before_network(httpx_mock, session, tmp_path):
    args = ["api", "executar", "POST", CENTRAL, *session[:2], "--confirmar"]
    assert "--saida" in invoke(*args).output
    existing = tmp_path / "destino"
    existing.write_text("preservado")
    for first in [[], ["--dry-run"]]:
        assert invoke(*first, *args, "--saida", existing).exit_code == 2
    assert existing.read_text() == "preservado"
    assert not httpx_mock.get_requests()
    hidden = native.clean([{"activation_url": "privado", "invite_url": "privado", "address": "ok"}])
    assert hidden == [{"activation_url": "[privado]", "invite_url": "[privado]", "address": "ok"}]


@pytest.mark.parametrize("problem", [None, "email", "issuer", "expired", "preview"])
def test_owner_link_requires_review_and_private_output(problem, session, tmp_path, httpx_mock):
    ticket = tmp_path / "input"
    ticket.write_text(json.dumps({"setup_ticket": "fmos_platform_action_" + "t" * 43}))
    set_access(ticket, 0o600)
    target = tmp_path / "private"
    args = [
        "api",
        "executar",
        "POST",
        CENTRAL,
        *session[:2],
        "--confirmar",
        "--saida",
        target,
        "--corpo",
        "@" + str(ticket),
    ]
    email = "exemplo@example.invalid"
    data = {
        "operation": "convidar_titular_sem_envio",
        "payload": {
            "owner_email": email,
            "owner_name": "Teste",
            "office_name": "Teste",
            "slug": "teste",
        },
    }
    httpx_mock.add_response(
        method="POST",
        url=native.ORIGIN + CENTRAL.replace("/issue", "/preview"),
        json={} if problem == "preview" else data,
    )
    domain = "example.invalid" if problem == "issuer" else "app.firmaos.com.br"
    link = "https://" + domain + "/auth/ativar-titular#convite=" + "a" * 43
    expiry = "2000-01-01T00:00:00Z" if problem == "expired" else "2099-01-01T00:00:00Z"
    if problem != "preview":
        httpx_mock.add_response(
            method="POST",
            url=native.ORIGIN + CENTRAL,
            json={
                "activation_url": link,
                "state": "pending",
                "expires_at": expiry,
                "owner_email": "other@example.invalid" if problem == "email" else email,
            },
        )
    result = invoke(*args)
    assert (
        link not in result.output
        and email not in result.output
        and "fmos_platform" not in result.output
    )
    if problem:
        assert result.exit_code == 4 and not target.exists()
        return
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["expires_at"] == expiry
    assert target.read_text() == link + "\n"
    assert is_private(target)


def test_team_invitation_only_writes_validated_link(session, tmp_path, httpx_mock):
    path = "/api/v1/office/hosted-invitations"
    target = tmp_path / "convite"
    body = {"email": "equipe@example.invalid", "display_name": "Equipe", "role": "assistant"}
    args = ["api", "executar", "POST", path, *session, "--confirmar", "--corpo", json.dumps(body)]
    assert invoke(*args).exit_code == 2 and not httpx_mock.get_requests()
    token = "p" * 43
    httpx_mock.add_response(
        json={"token": token, "invitation_id": str(uuid4()), "expires_at": "2099-01-01T00:00:00Z"},
    )
    result = invoke(*args, "--saida", target)
    assert result.exit_code == 0 and token not in result.output
    assert (
        target.read_text()
        == "https://app.firmaos.com.br/app/convite-escritorio#convite=" + token + "\n"
    )


def audit_headers(data=CSV):
    return {
        "Content-Type": "text/csv; charset=utf-8",
        "X-Content-SHA256": hashlib.sha256(data).hexdigest(),
        "X-Audit-Total": "3",
        "X-Audit-Exported": "1",
        "X-Audit-Truncated": "true",
        "X-Audit-Snapshot-At": SNAPSHOT,
    }


@pytest.mark.parametrize(
    "issue",
    [
        "hash",
        "total",
        "rows",
        "type",
        "truncation",
        "offset",
        "snapshot",
        "header",
        "body",
        "empty",
        "missing",
    ],
)
def test_audit_rejects_broken_pages(session, tmp_path, httpx_mock, issue):
    target = tmp_path / "resultado.csv"
    data = {
        "header": CSV.replace(b"actor_name", b"bad"),
        "body": CSV.replace(b"office,", b""),
        "empty": CSV.splitlines(keepends=True)[0],
    }.get(issue, CSV)
    headers = audit_headers(data)
    headers.update(
        {
            "hash": {"X-Content-SHA256": "0" * 64},
            "total": {"X-Audit-Total": "0"},
            "rows": {"X-Audit-Exported": "2"},
            "type": {"Content-Type": "text/plain"},
            "truncation": {"X-Audit-Truncated": "false"},
            "offset": {"X-Audit-Total": "1"},
            "snapshot": {"X-Audit-Snapshot-At": "2026-12-18T00:00:00Z"},
            "empty": {"X-Audit-Exported": "0"},
        }.get(issue, {})
    )
    if issue == "missing":
        del headers["X-Audit-Snapshot-At"]
    httpx_mock.add_response(content=data, headers=headers)
    result = invoke(
        "api",
        "executar",
        "GET",
        AUDIT,
        *session,
        *AUDIT_DATES,
        "--saida",
        target,
        "--filtro",
        "offset=1",
        "--filtro",
        "snapshot_at=" + SNAPSHOT,
    )
    assert result.exit_code == 4 and not target.exists(), result.output


def test_audit_continuation_receipt_and_final_page(httpx_mock, session, tmp_path):
    first, final = tmp_path / "lote1.csv", tmp_path / "lote2.csv"
    args = ["api", "executar", "GET", AUDIT, *session, *AUDIT_DATES, "--filtro", "limit:=1"]
    assert invoke(*args, "--saida", final, "--filtro", "offset=1").exit_code == 2
    assert not httpx_mock.get_requests()
    headers = {**audit_headers(), "X-Audit-Total": "2"}
    httpx_mock.add_response(content=CSV, headers=headers)
    report = json.loads(invoke(*args, "--saida", first).stdout)
    assert first.read_bytes() == CSV and report["estado"] == "parcial"
    assert report["truncated"] and report["next_offset"] == 1
    assert report["total"] == 2 and report["exported"] == 1
    assert report["snapshot_at"] == SNAPSHOT and "--filtro offset=1" in report["continuar"]
    assert httpx_mock.get_requests()[0].url.params["format"] == "csv"
    second = CSV.replace(b"abc,", b"xyz,")
    httpx_mock.add_response(
        content=second,
        headers={**audit_headers(second), "X-Audit-Total": "2", "X-Audit-Truncated": "false"},
    )
    report = json.loads(
        invoke(
            *args, "--saida", final, "--filtro", "offset=1", "--filtro", "snapshot_at=" + SNAPSHOT
        ).stdout
    )
    assert report["next_offset"] is None and not report["truncated"]
    assert final.read_bytes() == second and report["sha256"] == hashlib.sha256(second).hexdigest()


def test_audit_json_validates_metadata_and_redacts_output(httpx_mock, session):
    data = b'[{"token":"private"}]'
    httpx_mock.add_response(
        content=data, headers={**audit_headers(data), "Content-Type": "application/json"}
    )
    report = json.loads(invoke("api", "executar", "GET", AUDIT, *session, *AUDIT_DATES).stdout)
    assert report["next_offset"] == 1 and report["registros"] == [{"token": "[privado]"}]


@pytest.mark.parametrize("issue", [None, "type", "signature", "hash", "missing", "partial"])
def test_receipt_pdf_type_signature_and_hash(session, httpx_mock, tmp_path, issue):
    target = tmp_path / "receipt.pdf"
    args = [
        "api",
        "executar",
        "GET",
        PDF,
        *session,
        "--rota",
        "nature=expense",
        "--rota",
        "payment_id=" + str(uuid4()),
    ]
    assert invoke(*args).exit_code == 2 and not httpx_mock.get_requests()
    data = b"invalid" if issue == "signature" else b"%PDF-1.7\nvalid\n%%EOF\n"
    digest = hashlib.sha256(data).hexdigest()
    headers = {"Content-Type": "text/plain" if issue == "type" else "application/pdf"}
    if issue != "missing":
        headers["X-Content-SHA256"] = "0" * 64 if issue == "hash" else digest
    httpx_mock.add_response(
        content=data, headers=headers, status_code=206 if issue == "partial" else 200
    )
    result = invoke(*args, "--saida", target)
    if issue:
        assert result.exit_code == 4 and not target.exists()
    else:
        assert result.exit_code == 0 and json.loads(result.output)["sha256"] == digest
        assert target.read_bytes() == data and is_private(target)


@pytest.mark.parametrize(
    ("method", "path", "hint"),
    [
        ("POST", "hosted-deliveries/download", "web abrir"),
        ("PUT", "branding/logo-file", "transferir enviar-logotipo"),
        ("POST", "tasks/imports/plans/stage", "tarefas adicionar-lote"),
        ("POST", "tasks/imports/plans/approve", "tarefas aprovar-plano"),
        ("POST", "tasks/imports/plans/resume", "tarefas retomar-plano"),
        ("PUT", "timeline/hosted/migrations/upload", "historico enviar"),
    ],
)
def test_describe_special_routes_blocks_incompatible_transport(
    method, path, hint, httpx_mock, session
):
    route = "/api/v1/office/" + path
    info = json.loads(invoke("api", "descrever", method, route).stdout)
    assert not info["generica"] and info["modalidade"] and info["credencial"]
    assert hint in info["comando"]
    for first in [[], ["--dry-run"]]:
        result = invoke(*first, "api", "executar", method, route, *session, "--confirmar")
        assert result.exit_code == 2 and hint in result.output
    assert not httpx_mock.get_requests()


def test_api_simulation_checks_local_options_without_credentials(httpx_mock, tmp_path):
    no_session = ["--sessao", tmp_path / "absent"]
    args = ["--dry-run", "api", "executar"]
    assert invoke(*args, "GET", AUDIT, "--saida", tmp_path / "test.csv").exit_code == 2
    assert invoke(*args, "GET", PATH, *no_session).exit_code == 2
    assert invoke(*args, "GET", PATH, "--confirmar").exit_code == 2
    assert (
        invoke(*args, "POST", PATH, "--confirmar", "--preparar", "--chave", "write123").exit_code
        == 2
    )
    native_args = [*args, "POST", PATH, *no_session, "--escritorio", OFFICE]
    assert invoke(*native_args, "--arquivo", "file=absent").exit_code == 2
    result = invoke(*native_args, "--confirmar", *TASK_BODY)
    report = json.loads(result.stdout)
    assert report["confirmar"] and report["escrita"] and not report["permissoes_verificadas"]
    assert not httpx_mock.get_requests()


def make_session(exp, user="test"):
    data = (
        base64.urlsafe_b64encode(json.dumps({"exp": exp, "sub": user}).encode())
        .decode()
        .rstrip("=")
    )
    return "header." + data + ".signature"


@pytest.mark.parametrize("exp", [1, "invalid", None, True])
def test_session_invalid_or_expired_never_sent(session, httpx_mock, exp):
    token = make_session(exp)
    Path(session[1]).write_text(token)
    result = invoke("api", "executar", "POST", PATH, *session, "--confirmar", *TASK_BODY)
    assert result.exit_code == 3 and token not in result.output and not httpx_mock.get_requests()
    if type(exp) is int:
        assert "renovar" in result.output
        report = invoke("api", "sessao", *session[:2])
        assert json.loads(report.stdout)["renovar"] and token not in report.output


def test_no_retry_after_unauthorized_write(session, httpx_mock, tmp_path):
    target = tmp_path / "response"
    httpx_mock.add_response(status_code=401)
    result = invoke(
        "api", "executar", "POST", PATH, *session, "--confirmar", *TASK_BODY, "--saida", target
    )
    assert result.exit_code == 3 and "renovar" in result.output and not target.exists()
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("problem", [None, "other", "concurrent", "expired"])
def test_explicit_session_renewal(monkeypatch, session, problem):
    path = Path(session[1])
    previous = make_session(1)
    path.write_text(previous)
    renewed = make_session(
        2 if problem == "expired" else 4102444800, "other" if problem == "other" else "test"
    )

    def login(args):
        assert args.perfil == "equipe" and not args.aceitar_convite and not args.retomar_ativacao
        if problem == "concurrent":
            path.write_text(SESSION)
        with native.access.private_output(args.saida) as handle:
            handle.write(renewed.encode())

    monkeypatch.setattr(
        native.native_session, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    )
    monkeypatch.setattr(native.terminal, "login", login)
    result = invoke("api", "renovar", "equipe", *session[:2])
    assert previous not in result.output and renewed not in result.output
    if problem:
        assert result.exit_code == 3 and path.read_text() == (
            SESSION if problem == "concurrent" else previous
        )
    else:
        assert result.exit_code == 0 and json.loads(result.stdout)["renovada"]
        assert path.read_text() == renewed and is_private(path)
    assert not list(path.parent.glob(".firmaos-*"))


@pytest.mark.parametrize(
    ("path", "command"),
    [
        ("crm/journey-documents/download", "crm baixar-documento"),
        ("crm/journey-packages/download", "crm baixar-componente"),
        ("work-management/transcripts/{meeting_id}", "exportar transcricao"),
        ("timeline/hosted/legacy/fields", "exportar campos-importados"),
        ("hosted-deliveries", "exportar recibo-saida"),
    ],
)
def test_describe_whole_file_alternatives(path, command, httpx_mock, session, tmp_path):
    method = "POST" if path.startswith("crm") else "GET"
    route = "/api/v1/office/" + path
    info = json.loads(invoke("api", "descrever", method, route).stdout)
    assert command in info["comando"] and "MCP do escritório" in info["credencial"]
    if method == "POST":
        target = tmp_path / "incomplete"
        result = invoke(
            "api", "executar", method, route, *session, "--confirmar", "--saida", target
        )
        assert result.exit_code == 2 and command in result.output
        assert not target.exists() and not httpx_mock.get_requests()


@pytest.mark.parametrize("valid", [False, True])
def test_delivery_receipt_redeemed_only_with_destination(valid, session, tmp_path, httpx_mock):
    route = "/api/v1/office/hosted-deliveries/{request_id}/artifact"
    target = tmp_path / "saida.zip"
    args = [
        "api",
        "executar",
        "POST",
        route,
        "--rota",
        "request_id=" + str(uuid4()),
        *session,
        "--corpo",
        json.dumps({"receipt_id": str(uuid4())}),
        "--confirmar",
    ]
    assert invoke(*args).exit_code == 2 and not httpx_mock.get_requests()
    payload = b"PK\x03\x04fixture"
    digest = hashlib.sha256(payload).hexdigest()
    httpx_mock.add_response(
        content=payload,
        headers={
            "Content-Type": "application/zip",
            "X-Content-SHA256": digest if valid else "0" * 64,
        },
    )
    result = invoke(*args, "--saida", target)
    if valid:
        assert result.exit_code == 0 and json.loads(result.output)["sha256"] == digest
        assert target.read_bytes() == payload
    else:
        assert result.exit_code == 4 and not target.exists()


def test_api_dry_run_mcp_uses_exact_envelope(httpx_mock):
    result = invoke(
        "--dry-run",
        "api",
        "executar",
        "POST",
        PATH,
        "--confirmar",
        "--corpo",
        '{"title":"Teste"}',
        "--chave",
        "write-123",
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["via"] == "mcp" and report["argumentos"]["confirm"] is True
    assert report["argumentos"]["prepare"] is False and not httpx_mock.get_requests()


def test_statement_route_distinguishes_mcp_and_multipart(session, tmp_path, httpx_mock):
    path = "/api/v1/office/finance/hosted-reconciliation/imports/preview"
    command = ["api", "executar", "POST", path]
    result = invoke("--dry-run", *command)
    assert result.exit_code == 2 and "v1.finance.preview_hosted_statement" in result.output
    source = tmp_path / "extrato.csv"
    source.write_text("date,value\n")
    args = [*command, *session, "--confirmar", "--arquivo", "file=" + str(source)]
    assert invoke("--dry-run", *args).exit_code == 2 and not httpx_mock.get_requests()
    httpx_mock.add_response(json={"ok": True})
    result = invoke(*args, "--form", "account_id=" + str(uuid4()))
    assert result.exit_code == 0, result.output
    assert b"date,value" in httpx_mock.get_requests()[0].content

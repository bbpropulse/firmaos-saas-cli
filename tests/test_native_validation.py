"""Offline contract checks shared by API session and OAuth requests."""

import json
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from file_permissions import set_access

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos import native
from cli_anything.firmaos.core.contracts import local_alias
from cli_anything.firmaos.native_validation import validate_alias, validate_request

OFFICE = str(uuid4())
BASE = "/api/v1/office/"
SESSION = ["--sessao", "synthetic.session", "--escritorio", OFFICE]
STAMP = "2026-12-20T10:00:00-03:00"


def invoke(*args, dry_run=False):
    prefix = ["--dry-run"] if dry_run else []
    return CliRunner().invoke(entry.cli, ["--json", *prefix, "api", "executar", *args])


@pytest.fixture
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("An invalid API request tried to open a session")

    monkeypatch.setattr(native.native_session, "read_session", refuse)
    monkeypatch.setattr(entry, "Auth", refuse)
    monkeypatch.setattr(entry, "McpClient", refuse)


def sample_path(operation):
    path = {}
    for p in operation.get("parameters", ()):
        if p["in"] != "path":
            continue
        schema = p["schema"]
        value = "oficina" if p["name"] == "slug" else OFFICE
        if schema.get("format") == "date":
            value = "2026-01-01"
        path[p["name"]] = schema.get("enum", [value])[0]
    return path


def test_omissions_across_the_whole_catalog_fail_before_auth(offline, httpx_mock):
    queries = bodies = 0
    for route, operation in native.catalog()["operations"].items():
        required = [
            p["name"]
            for p in operation.get("parameters", ())
            if p["in"] == "query" and p.get("required")
        ]
        request = operation.get("requestBody", {})
        needs_json = request.get("required") and "application/json" in request["content"]
        if not required and not needs_json:
            continue
        path = sample_path(operation)
        # Even routes that require a special transport must have a usable contract.
        with pytest.raises(click.UsageError) as missing:
            validate_request(operation, path, {}, None)
        if required:
            queries += 1
            assert all(name in str(missing.value) for name in required), route
        if needs_json:
            bodies += 1
            assert "--corpo" in str(missing.value), route

        method, template = route.split(" ", 1)
        args = [method, template, *SESSION]
        for key, value in path.items():
            args.extend(["--rota", f"{key}={value}"])
        if method != "GET":
            args.append("--confirmar")
        for dry_run in (True, False):
            result = invoke(*args, dry_run=dry_run)
            assert result.exit_code == 2, (route, result.output, result.exception)
    assert queries >= 49 and bodies >= 389
    assert not httpx_mock.get_requests()


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        ("--filtro", "limit=201", "200"),
        ("--filtro", "limit:=9999999", "200"),
        ("--filtro", "limit:=true", "limit"),
        ("--filtro", "limit:=50.0", "limit"),
        ("--filtro", "limit:=50.9", "limit"),
        ("--filtro", "offset=-1", "offset"),
        ("--filtro", "q:=null", "q"),
        ("--filtro", "scope=PRIVADO", "scope"),
        ("--filtro", "status=PRIVADO", "status"),
        ("--filtro", "due_from=2026-02-29", "due_from"),
        ("--filtro", "team_id=PRIVADO", "team_id"),
        ("--filtro", "inexistente=PRIVADO", "--filtro"),
        ("--corpo", "null", "--corpo"),
        ("--corpo", "[]", "--corpo"),
        ("--corpo", "{}", "title"),
        ("--corpo", '{"title":""}', "title"),
        ("--corpo", '{"title":"PRIVADO","points":true}', "points"),
        ("--corpo", '{"title":"PRIVADO","start_at":"2026-12-29"}', "start_at"),
        ("--corpo", '{"title":"PRIVADO","estimated_minutes":0}', "estimated_minutes"),
        ("--corpo", '{"title":"PRIVADO","watcher_member_ids":["invalid"]}', "watcher_member_ids"),
    ],
)
def test_session_and_oauth_reject_invalid_inputs_without_echoing_values(
    offline, option, value, expected
):
    messages = set()
    for mode in (SESSION, []):
        args = ["GET", BASE + "tasks", *mode]
        if option == "--corpo":
            args = ["POST", BASE + "tasks", *mode, "--chave", "test-123", "--confirmar"]
        for dry_run in (True, False):
            result = invoke(*args, option, value, dry_run=dry_run)
            assert result.exit_code == 2
            assert "PRIVADO" not in result.output
            if mode and expected in {"team_id", "points", "watcher_member_ids"}:
                # Dedicated-only fields are not exposed at all in the hosted session.
                assert "campo desconhecido" in result.output.lower()
                continue
            assert expected in result.output
            messages.add(result.output)
    assert len(messages) == 1


def test_nested_json_references_and_path_choices_are_checked(offline, tmp_path):
    args = [
        "POST",
        BASE + "crm/journey/{environment}/sales-export",
        *SESSION,
        "--saida",
        tmp_path / "sales.csv",
        "--confirmar",
    ]
    for environment, item, expected in (
        ("PRIVADO", {"id": OFFICE, "revision": 1}, "environment"),
        ("lab", {"id": "PRIVADO", "revision": 1}, "items.id"),
        ("training", {"id": OFFICE}, "revision"),
        ("lab", {"id": OFFICE, "revision": 1, "extra": "PRIVADO"}, "desconhecido"),
    ):
        body = {"mode": "selection", "revision": 1, "items": [item]}
        for dry_run in (True, False):
            result = invoke(
                *args,
                "--rota",
                "environment=" + environment,
                "--corpo",
                json.dumps(body),
                dry_run=dry_run,
            )
            assert result.exit_code == 2, result.output
            assert expected in result.output and "PRIVADO" not in result.output
    assert not (tmp_path / "sales.csv").exists()


def test_profile_filters_are_required_before_lookup_and_only_for_oauth(offline):
    spec = local_alias("v1.clients.delete")
    description = CliRunner().invoke(
        entry.cli, ["--json", "api", "descrever", "DELETE", spec["path"]]
    )
    contract = json.loads(description.stdout)
    assert contract["filtros_obrigatorios_mcp"]["expected_updated_at"]["format"] == "date-time"
    native_filters = [p for p in contract["parameters"] if p["in"] == "query"]
    assert native_filters[0]["name"] == "expected_updated_at" and not native_filters[0]["required"]
    args = ["DELETE", spec["path"], "--rota", "client_id=" + OFFICE]
    assert invoke(*args, *SESSION, dry_run=True).exit_code == 0
    for dry_run in (True, False):
        result = invoke(*args, "--chave", "delete-01", "--preparar", dry_run=dry_run)
        assert result.exit_code == 2 and "expected_updated_at" in result.output
    query = ["--filtro", "expected_updated_at=" + STAMP]
    assert invoke(*args, *SESSION, *query, dry_run=True).exit_code == 0
    result = invoke(*args, "--chave", "delete-01", "--preparar", *query, dry_run=True)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["argumentos"]["query"] == {"expected_updated_at": STAMP}

    for alias, name in (
        ("v1.crm.agent_configuration", "environment"),
        ("v1.inbox.send_case_message", "conversation_id"),
    ):
        spec = local_alias(alias)
        operation = native.definition(spec["method"], spec["path"])
        with pytest.raises(click.UsageError, match=name):
            validate_alias(spec, {"path_parameters": sample_path(operation)})


def test_http_parameters_keep_their_original_values(monkeypatch, httpx_mock):
    monkeypatch.setattr(native.native_session, "read_session", lambda path: "synthetic")
    httpx_mock.add_response(json={"clients": []})
    ids = [str(uuid4()), str(uuid4())]
    args = [
        "GET",
        BASE + "clients",
        *SESSION,
        "--filtro",
        "tag_ids:=" + json.dumps(ids),
        "--filtro",
        "offset=1",
        "--filtro",
        "limit:=5",
    ]
    assert invoke(*args, dry_run=True).exit_code == 0 and not httpx_mock.get_requests()
    result = invoke(*args)
    assert result.exit_code == 0, result.output
    params = httpx_mock.get_requests()[0].url.params
    assert params.get_list("tag_ids") == ids
    assert params["offset"] == "1" and params["limit"] == "5"


def test_oauth_checks_write_options_before_lookup_and_preserves_the_envelope(monkeypatch):
    requests = []
    spec = local_alias("v1.tasks.create")

    class Recorder:
        def call(self, tool, args):
            requests.append((tool, args))
            if tool == "processa_list_capabilities":
                return [{**spec, "ferramentas": ["processa_write_api"]}]
            return {"ok": True}

        def close(self):
            pass

    monkeypatch.setattr(entry, "McpClient", lambda *a, **kw: Recorder())
    body = {"title": "Teste", "due_at": STAMP, "subtasks": ["Conferir prazo"]}
    args = ["POST", spec["path"], "--chave", "task-0001", "--corpo", json.dumps(body)]
    for dry_run in (True, False):
        assert invoke(*args, "--preparar", "--confirmar", dry_run=dry_run).exit_code == 2
    preview = json.loads(invoke(*args, dry_run=True).stdout)
    assert preview["argumentos"]["confirm"] is False and preview["exige_confirmacao"]
    assert invoke(*args).exit_code == 2 and not requests
    for option in ("--preparar", "--confirmar"):
        preview = json.loads(invoke(*args, option, dry_run=True).stdout)
        assert preview["argumentos"]["body"] == body and not requests
        assert invoke(*args, option).exit_code == 0
        assert requests == [
            ("processa_list_capabilities", {}),
            ("processa_write_api", preview["argumentos"]),
        ]
        requests.clear()


def test_oauth_rejects_undeclared_bodies_before_lookup(offline):
    spec = local_alias("v1.notifications.mark_all_read")
    args = [spec["method"], spec["path"], "--chave", "test-123", "--preparar"]
    assert invoke(*args, dry_run=True).exit_code == 0
    for dry_run in (True, False):
        result = invoke(*args, "--corpo", "{}", dry_run=dry_run)
        assert result.exit_code == 2 and "corpo" in result.output
    with pytest.raises(click.UsageError, match="formulário"):
        validate_alias(spec, {"form_fields": {"extra": "value"}})


def test_multipart_schema_rejects_invalid_form_values(offline, tmp_path):
    source = tmp_path / "statement.csv"
    source.write_text("data,valor\n")
    args = [
        "POST",
        BASE + "finance/hosted-reconciliation/imports/preview",
        *SESSION,
        "--confirmar",
        "--arquivo",
        "file=" + str(source),
    ]
    for options in (
        ["--form", "account_id=PRIVADO"],
        ["--form", "account_id=" + OFFICE, "--form", "format=PRIVADO"],
    ):
        for dry_run in (True, False):
            result = invoke(*args, *options, dry_run=dry_run)
            assert (
                result.exit_code == 2
                and "--form" in result.output
                and "PRIVADO" not in result.output
            )


@pytest.mark.parametrize(
    ("model", "param"),
    [
        ("tasks/{task_id}", "task_id"),
        ("crm/cases/{case_id}", "case_id"),
        ("crm/contacts/{contact_id}", "contact_id"),
    ],
)
def test_archive_only_accepts_query_and_reports_the_effect(
    model, param, tmp_path, monkeypatch, httpx_mock
):
    args = [
        "POST",
        BASE + model + "/archive",
        *SESSION,
        "--confirmar",
        "--rota",
        param + "=" + OFFICE,
        "--filtro",
        "expected_updated_at=" + STAMP,
    ]
    source = tmp_path / "exemplo.json"
    source.write_text('{"archived":false}')
    mcp = ["POST", args[1], "--chave", "archive-01", "--preparar", "--rota", param + "=" + OFFICE]
    for mode in (args[:-2], mcp):
        missing = invoke(*mode, "--filtro", "archived=false", dry_run=True)
        assert missing.exit_code == 2 and "expected_updated_at" in missing.output
    with monkeypatch.context() as ctx:
        ctx.setattr(native.native_session, "read_session", lambda *_: pytest.fail("session read"))
        for option, value in (
            ("--corpo", source.read_text()),
            ("--corpo", "null"),
            ("--form", "archived=false"),
            ("--arquivo", f"file={source}"),
            ("--binario", str(source)),
        ):
            for dry_run in (True, False):
                result = invoke(*args, option, value, dry_run=dry_run)
                assert result.exit_code == 2, result.output
    assert not httpx_mock.get_requests()
    monkeypatch.setattr(native.native_session, "read_session", lambda path: "teste")
    for choice in (None, "archived=true", "archived=false", "archived:=false"):
        filters = ["--filtro", choice] if choice else []
        preview = invoke(*args, *filters, dry_run=True)
        assert preview.exit_code == 0, preview.output
        archived = not choice or "true" in choice
        assert json.loads(preview.stdout)["efeito"] == ("arquivar" if archived else "restaurar")
        planned = invoke(*mcp, "--filtro", "expected_updated_at=" + STAMP, *filters, dry_run=True)
        assert planned.exit_code == 0, planned.output
        assert json.loads(planned.stdout)["efeito"] == json.loads(preview.stdout)["efeito"]
        if not archived:
            httpx_mock.add_response(json={"archived": False})
            result = invoke(*args, *filters)
            assert result.exit_code == 0, result.output
            request = httpx_mock.get_requests()[-1]
            assert request.url.params["archived"] == "false"
            assert request.url.params["expected_updated_at"] == STAMP
            assert not request.content


@pytest.mark.parametrize("commit", [False, True])
def test_native_statement_enforces_file_size_and_format_before_auth(
    commit, tmp_path, monkeypatch, httpx_mock
):
    endpoint = BASE + "finance/hosted-reconciliation/imports" + ("" if commit else "/preview")
    args = ["POST", endpoint, *SESSION, "--confirmar", "--form", "account_id=" + OFFICE]
    if commit:
        args.extend(["--form", "preview_digest=" + "a" * 64, "--form", "request_id=" + OFFICE])
    limit = 10 * 1024 * 1024
    with monkeypatch.context() as ctx:
        ctx.setattr(native.native_session, "read_session", lambda _: pytest.fail("session read"))
        for name, size in (("huge.csv", limit + 1), ("empty.ofx", 0), ("unknown.txt", 13)):
            file = tmp_path / name
            with file.open("wb") as f:
                f.truncate(size)
            for dry_run in (True, False):
                r = invoke(*args, "--arquivo", f"file={file}", dry_run=dry_run)
                assert r.exit_code == 2, r.output
        assert not httpx_mock.get_requests()
    monkeypatch.setattr(native.native_session, "read_session", lambda _: "teste")
    for name, data, form in (
        ("valid.CSV", b"y" * limit, []),
        ("unknown.txt", b"x", ["--form", "format=ofx"]),
    ):
        file = tmp_path / name
        file.write_bytes(data)
        command = [*args, "--arquivo", f"file={file}", *form]
        assert invoke(*command, dry_run=True).exit_code == 0
        httpx_mock.add_response(json={"ok": True})
        result = invoke(*command)
        assert result.exit_code == 0, result.output
        sent = httpx_mock.get_requests()[-1]
        assert data in sent.content
        if form:
            assert (
                b'name="format"\r\n\r\nofx' in sent.content and b"application/x-ofx" in sent.content
            )


def description(method, path):
    r = CliRunner().invoke(entry.cli, ["--json", "api", "descrever", method, path])
    assert r.exit_code == 0, r.output
    return json.loads(r.stdout)


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("tasks", {"title": "Teste"}),
        (
            "calendar/events",
            {"title": "Teste", "start_at": STAMP, "end_at": "2026-12-20T11:00:00-03:00"},
        ),
        ("crm/contacts", {"name": "Teste"}),
        ("crm/cases", {"title": "Teste", "first_entry": "Teste", "contact_id": OFFICE}),
    ],
)
def test_manual_session_creation_key_is_uuid_only(route, body, monkeypatch, httpx_mock):
    path = BASE + route
    params = description("POST", path)["parameters"]
    assert any(
        p["name"] == "Idempotency-Key" and p["schema"].get("format") == "uuid" for p in params
    )
    args = ["POST", path, *SESSION, "--confirmar", "--corpo", json.dumps(body)]
    with monkeypatch.context() as ctx:
        ctx.setattr(native.native_session, "read_session", lambda _: pytest.fail("session read"))
        for dry_run in (True, False):
            r = invoke(*args, "--chave", "teste-0001", dry_run=dry_run)
            assert r.exit_code == 2 and "--chave" in r.output
        assert not httpx_mock.get_requests()
        assert invoke(*args, dry_run=True).exit_code == 0
    monkeypatch.setattr(native.native_session, "read_session", lambda _: "teste")
    httpx_mock.add_response(json={"ok": True})
    result = invoke(*args, "--chave", OFFICE)
    assert result.exit_code == 0, result.output
    assert httpx_mock.get_requests()[-1].headers["Idempotency-Key"] == OFFICE


def test_session_calendar_only_accepts_hosted_filters(monkeypatch, httpx_mock):
    path = BASE + "calendar/events"
    filters = {
        p["name"]: p["schema"] for p in description("GET", path)["parameters"] if p["in"] == "query"
    }
    assert set(filters) == {"start", "end", "limit", "offset", "processo_id", "event_type"}
    assert filters["event_type"]["enum"] == ["other"]
    args = ["GET", path, *SESSION, "--filtro", "start=2026-01-01", "--filtro"]
    with monkeypatch.context() as ctx:
        ctx.setattr(native.native_session, "read_session", lambda _: pytest.fail("session read"))
        for invalid in (
            ["end=2026-01-02", "--filtro", "event_type=audiencia"],
            ["end=2026-01-02", "--filtro", "summary_only=true"],
            ["end=2025-12-31"],
            ["end=2027-01-03"],
        ):
            for dry_run in (True, False):
                r = invoke(*args, *invalid, dry_run=dry_run)
                assert r.exit_code == 2, r.output
        assert not httpx_mock.get_requests()
    monkeypatch.setattr(native.native_session, "read_session", lambda _: "teste")
    httpx_mock.add_response(json={"ok": True})
    result = invoke(*args, "end=2027-01-02", "--filtro", "event_type=other")
    assert result.exit_code == 0, result.output
    assert httpx_mock.get_requests()[0].url.params["event_type"] == "other"


def test_asaas_raw_json_requires_valid_private_input(offline, tmp_path):
    route = BASE + "finance/hosted-asaas"
    spec = description("PUT", route)["requestBody"]
    schema = spec["content"]["application/json"]["schema"]
    assert spec["required"] and set(schema["required"]) == {
        "api_key",
        "account_id",
        "expected_revision",
    }
    assert schema["properties"]["api_key"]["writeOnly"] is True
    command = ["PUT", route, *SESSION, "--confirmar"]
    key = "$aact_hmlg_" + "exemplo"
    body = {"account_id": OFFICE, "api_key": key, "expected_revision": None}
    source = tmp_path / "asaas.json"
    source.write_text(json.dumps(body))
    set_access(source, 0o644)
    for dry_run in (True, False):
        for options in ([], ["--corpo", json.dumps(body)], ["--corpo", "@" + str(source)]):
            r = invoke(*command, *options, dry_run=dry_run)
            assert r.exit_code == 2 and key not in r.output
    set_access(source, 0o600)
    for invalid in (
        {"account_id": OFFICE, "api_key": key},
        {**body, "api_key": "exemplo"},
        {**body, "api_key": key + "X" * 4096},
        {**body, "account_id": "exemplo"},
        {**body, "expected_revision": ""},
        {**body, "extra": 42},
    ):
        source.write_text(json.dumps(invalid))
        for dry_run in (True, False):
            r = invoke(*command, "--corpo", "@" + str(source), dry_run=dry_run)
            assert r.exit_code == 2 and key not in r.output
    source.write_text(json.dumps(body))
    preview = invoke(*command, "--corpo", "@" + str(source), dry_run=True)
    assert preview.exit_code == 0 and key not in preview.output


def test_asaas_private_stdin_is_forwarded_without_echo(monkeypatch, httpx_mock):
    monkeypatch.setattr(native.native_session, "read_session", lambda _: "teste")
    path = BASE + "finance/hosted-asaas"
    body = {"account_id": OFFICE, "api_key": "$aact_hmlg_exemplo", "expected_revision": OFFICE}
    httpx_mock.add_response(json={"ok": True})
    r = CliRunner().invoke(
        entry.cli,
        ["--json", "api", "executar", "PUT", path, *SESSION, "--corpo", "-", "--confirmar"],
        input=json.dumps(body),
    )
    assert r.exit_code == 0 and body["api_key"] not in r.output
    assert json.loads(httpx_mock.get_requests()[0].content) == body

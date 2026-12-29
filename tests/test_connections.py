"""Exercise native connection management with the official transport and a fake opener."""

import json
import os
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from file_permissions import is_private, set_access

from cli_anything.firmaos import connections

OFFICE = str(uuid4())
CONNECTION = str(uuid4())
ORIGIN = "https://api.firmaos.com.br"
SESSION = "eyJhbGciOiJub25lIn0.eyJleHAiOjQxMDI0NDQ4MDAsInN1YiI6InRlc3QifQ.sig"
PUBLIC = {"id": CONNECTION, "label": "Teste", "revoked_at": None}
BODY = ["--nome", "Teste", "--saida", "pessoal"]
SERVICES = [
    ("escritorio", OFFICE, "/api/v1/office/hosted-mcp-connections", "/mcp", "fmos_mcp_"),
    ("central", None, "/api/v1/platform/mcp/connections", "/mcp/plataforma", "fmos_platform_"),
    (
        "portal",
        "meu-teste",
        "/api/v1/hosted-client-portal/meu-teste/mcp-connections",
        "/portal/mcp",
        "fmos_pmt_",
    ),
]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    session = tmp_path / "sessao"
    session.write_text(SESSION)
    set_access(session, 0o600)
    monkeypatch.setattr(connections.access, "build_opener", Mock(side_effect=AssertionError))


def invoke(action, role, office, *options, dry=False, expected=0):
    group = click.Group()
    connections.register(group)
    args = ["conexoes", action, role, "--sessao", "sessao"]
    if office is not None:
        args.extend(["--escritorio", office])
    result = CliRunner().invoke(
        group,
        [*args, *options],
        obj={"dry_run": dry, "emit": lambda value: click.echo(json.dumps(value))},
    )
    assert SESSION not in result.output
    assert "fmos_" not in result.output
    assert result.exit_code == expected, (result.exception, result.output)
    return result if expected else json.loads(result.output)


@pytest.mark.parametrize(("role", "office", "path", "endpoint", "prefix"), SERVICES)
def test_list_issue_revoke_use_distinct_audiences(
    role, office, path, endpoint, prefix, tmp_path, monkeypatch
):
    token = prefix + "x" * 43
    expected = ["GET", "POST", "DELETE"]
    writable = role != "escritorio"
    public = {**PUBLIC, "allow_write": True} if writable else PUBLIC

    def respond(request, timeout):
        assert timeout == 30
        assert request.get_header("Authorization") == "Bearer " + SESSION
        assert request.get_header("X-office-id") == (OFFICE if role == "escritorio" else None)
        method = expected.pop(0)
        assert request.get_method() == method
        assert request.full_url == ORIGIN + path + ("/" + CONNECTION if method == "DELETE" else "")
        if method == "GET":
            data = {"connections": [{**public, "token": token, "credentials": SESSION}]}
        elif method == "POST":
            output = tmp_path / "pessoal"
            if os.name == "nt":
                # The issuing process holds an exclusive handle until the token is saved.
                with pytest.raises(PermissionError) as locked:
                    output.read_bytes()
                assert locked.value.winerror == 32 or locked.value.errno == 13
            else:
                assert is_private(output)
            body = {"label": "Teste"}
            if writable:
                body["allow_write"] = True
            assert json.loads(request.data) == body
            data = (
                public
                if role == "central"
                else {"connection": public, "endpoint": ORIGIN + endpoint}
            )
            data = {**data, "token": token}
        else:
            return BytesIO(b"")
        return BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(
        connections.access, "build_opener", lambda *_: SimpleNamespace(open=respond)
    )
    assert invoke("listar", role, office)["conexoes"] == [public]
    extra = ["--escrita"] if writable else []
    result = invoke("emitir", role, office, *BODY, *extra, "--confirmar")
    assert result["endpoint"] == ORIGIN + endpoint
    assert result["conexao"] == public
    assert is_private(tmp_path / "pessoal")
    assert (tmp_path / "pessoal").read_text() == token + "\n"
    revoked = invoke("revogar", role, office, "--conexao", CONNECTION, "--confirmar")
    assert revoked["conexao_revogada"] == CONNECTION
    assert expected == []


@pytest.mark.parametrize(
    ("action", "options"),
    [("listar", []), ("emitir", BODY), ("revogar", ["--conexao", CONNECTION])],
)
def test_dry_run_never_reads_or_writes_a_file(action, options, tmp_path):
    (tmp_path / "sessao").unlink()
    assert invoke(action, "equipe", OFFICE, *options, dry=True)["simulacao"]
    assert not (tmp_path / "pessoal").exists()
    if action != "listar":
        assert "--confirmar" in invoke(action, "equipe", OFFICE, *options, expected=2).output


@pytest.mark.parametrize(
    ("role", "office"),
    [("portal", None), ("portal", "abc/xyz"), ("central", OFFICE), ("equipe", "slug")],
)
def test_invalid_scopes_never_send_credentials(role, office):
    invoke("listar", role, office, expected=2)


def test_office_tokens_are_read_only_and_require_private_input(tmp_path):
    assert (
        "login"
        in invoke(
            "emitir", "escritorio", OFFICE, *BODY, "--escrita", "--confirmar", expected=2
        ).output
    )
    set_access((tmp_path / "sessao"), 0o644)
    assert "0600" in invoke("listar", "escritorio", OFFICE, expected=3).output
    assert not (tmp_path / "pessoal").exists()


def test_no_overwrite_or_issue_on_existing_destination(tmp_path):
    destination = tmp_path / "pessoal"
    destination.write_text("anterior")
    error = invoke("emitir", "plataforma", None, *BODY, "--confirmar", expected=1)
    assert isinstance(error.exception, FileExistsError)
    assert destination.read_text() == "anterior"


@pytest.mark.parametrize("failure", ["invalid_token", "endpoint", "fsync", "rollback"])
def test_lost_or_unexpected_credential_is_revoked_only_in_original_office(
    monkeypatch, tmp_path, failure
):
    response = {
        "connection": PUBLIC,
        "token": ("fmos_platform_" if failure == "invalid_token" else "fmos_mcp_") + "x" * 43,
        "endpoint": ORIGIN + ("/other" if failure == "endpoint" else "/mcp"),
    }
    if failure in {"fsync", "rollback"}:
        monkeypatch.setattr(connections.access.os, "fsync", Mock(side_effect=OSError("fake")))
    api = Mock(side_effect=[response, ValueError(SESSION) if failure == "rollback" else {}])
    monkeypatch.setattr(connections.access, "request_api", api)
    error = invoke(
        "emitir",
        "escritorio",
        OFFICE,
        *BODY,
        "--confirmar",
        expected=1 if failure == "fsync" else 5,
    )
    assert not (tmp_path / "pessoal").exists()
    assert [call.args[3] for call in api.call_args_list] == ["POST", "DELETE"]
    assert all(str(call.kwargs["office_id"]) == OFFICE for call in api.call_args_list)
    assert api.call_args.args[1] == "/api/v1/office/hosted-mcp-connections/" + CONNECTION
    if failure == "rollback":
        assert CONNECTION in error.output


def test_refused_request_is_not_retried_or_echoed(monkeypatch, tmp_path):
    api = Mock(side_effect=ValueError("Recusada (HTTP 403) " + SESSION))
    monkeypatch.setattr(connections.access, "request_api", api)
    error = invoke("emitir", "portal", "meu-teste", *BODY, "--confirmar", expected=3)
    assert "HTTP 403" in error.output
    assert not (tmp_path / "pessoal").exists()
    api.assert_called_once()


def test_api_connect_and_connection_issue_share_the_same_command(tmp_path):
    from cli_anything.firmaos.firmaos_cli import cli

    args = [
        "portal",
        "--escritorio",
        "meu-teste",
        "--sessao",
        "sem-sessao-real",
        *BODY,
        "--escrita",
    ]
    assert cli.commands["api"].commands["conectar"] is cli.commands["conexoes"].commands["emitir"]
    outputs = []
    for command in [["api", "conectar"], ["conexoes", "emitir"]]:
        result = CliRunner().invoke(cli, ["--json", "--dry-run", *command, *args])
        assert result.exit_code == 0, result.output
        outputs.append(json.loads(result.stdout))
    assert outputs[0] == outputs[1]
    assert outputs[0]["escrita"] and outputs[0]["endpoint"] == ORIGIN + "/portal/mcp"
    assert not (tmp_path / "pessoal").exists()


def test_expired_session_fails_before_any_connection_request(monkeypatch, tmp_path):
    (tmp_path / "sessao").write_text("header.eyJleHAiOjF9.signature")
    api = Mock(side_effect=AssertionError)
    monkeypatch.setattr(connections.access, "request_api", api)
    error = invoke("emitir", "portal", "meu-teste", *BODY, "--confirmar", expected=3)
    assert "renovar" in error.output and not (tmp_path / "pessoal").exists()
    api.assert_not_called()

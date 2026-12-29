"""Private integration operations must keep secrets off argv, logs and stdout."""

import hashlib
import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from file_permissions import is_private, set_access
from PIL import Image

from cli_anything.firmaos import private

SESSION = "eyJhbGciOiJub25lIn0.eyJleHAiOjQxMDI0NDQ4MDAsInN1YiI6InRlc3QifQ.sig"


def invoke(args, *, dry=False, expected=0, auth=None, credential=None):
    @click.group()
    def cli():
        pass

    private.register(cli)
    result = CliRunner().invoke(
        cli,
        args,
        obj={
            "emit": lambda value: click.echo(json.dumps(value)),
            "dry_run": dry,
            "credential": credential,
            "oauth": lambda: auth,
        },
    )
    assert result.exit_code == expected, (result.exception, result.output)
    return result.output if expected else json.loads(result.output)


def interactive(monkeypatch):
    monkeypatch.setattr(private, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)))


def test_private_preview_and_simulation_never_read_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(private.setup, "run", lambda _: pytest.fail("leu dados privados"))
    monkeypatch.setattr(private.access, "transfer_file", lambda *_: pytest.fail("chamou API"))
    for action in private._SETUP_ACTIONS:
        extra = ["--canal", "teste", "--saida", str(tmp_path / "qr")] if action == "parear" else []
        assert invoke(["integracao", action, *extra], dry=True)["simulacao"]
    invoke(["integracao", "parear"], dry=True, expected=2)
    target = tmp_path / "saida"
    report = invoke(
        ["transferir", "baixar-documento", "--recurso", str(uuid4()), "--saida", str(target)],
        credential=tmp_path / "sem-leitura",
        dry=True,
    )
    assert report["perfil"] == "portal" and not target.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["integracao", "salvar"],
        ["integracao", "parear"],
        ["transferir", "enviar-arquivo"],
        ["transferir", "enviar-logotipo"],
    ],
)
def test_writes_require_explicit_confirmation(args):
    assert "--confirmar" in invoke(args, expected=2)


def test_link_credential_and_secrets_use_private_input_only(monkeypatch):
    interactive(monkeypatch)
    office = uuid4()
    ticket = "fmos_private_" + "a" * 42
    session = "token.falso.teste"
    key = "chave-confidencial"
    link = f"https://app.firmaos.com.br/mcp/configurar#office={office}&request={ticket}"
    inputs = iter([link, session, key])
    monkeypatch.setattr(private.setup, "private_input", lambda *_: next(inputs))
    called = []

    def api(origin, path, token, method, body, *, office_id, **opts):
        assert origin == "https://api.firmaos.com.br" and method == "POST"
        assert str(office_id) == str(office) and token == session
        assert body["setup_ticket"] == ticket
        called.append(path)
        if path.endswith("/private-setup"):
            return {"provider": "openrouter", "office_id": str(office)}
        if path.endswith("/read"):
            return {"version": 2}
        assert path.endswith("/save") and body["payload"] == {"api_key": key, "expected_version": 2}
        return {"saved": True, "version": 3, "token": key}

    monkeypatch.setattr(private.setup, "request_api", api)
    result = invoke(["integracao", "salvar", "--confirmar"])
    assert len(called) == 3 and result == {"saved": True, "version": 3}


def test_reject_external_setup_origin_and_never_print_ticket(monkeypatch):
    interactive(monkeypatch)
    secret = "fmos_private_NAO_EXIBIR"
    monkeypatch.setattr(
        private.setup,
        "private_input",
        lambda *_: f"https://outro.invalid/mcp/configurar#office={uuid4()}&request={secret}",
    )
    monkeypatch.setattr(private.setup, "request_api", lambda *_: pytest.fail("API externa"))
    assert secret not in invoke(["integracao", "consultar"], expected=4)


def test_integration_does_not_accept_secret_command_flags_or_unprotected_stdin():
    assert "terminal" in invoke(["integracao", "consultar"], expected=2)
    for flag in ("--token", "--senha", "--link", "--api", "--app"):
        invoke(["integracao", "consultar", flag], expected=2)


def test_oauth_download_uses_only_approved_office_origin_and_checks_integrity(
    monkeypatch, tmp_path
):
    original = b"1234"
    digest = hashlib.sha256(original).hexdigest()
    resource = str(uuid4())
    target = tmp_path / "original.bin"
    token = "fmos_oot_" + "x" * 43
    auth = SimpleNamespace(endpoint="https://api.firmaos.com.br/mcp", token=lambda: token)

    def download(origin, path, credential, method):
        assert origin == "https://api.firmaos.com.br" and credential == token and method == "GET"
        assert path == f"/mcp/files/bank-statements/{resource}?expected_sha256={digest}"
        result = BytesIO(original)
        result.status = 200
        result.headers = Message()
        result.headers["Content-Type"] = "application/octet-stream"
        result.headers["X-Content-SHA256"] = digest
        result.headers["Content-Length"] = str(len(original))
        return result

    monkeypatch.setattr(private.access, "_portal_transfer", download)
    args = [
        "transferir",
        "baixar-extrato-original",
        "--recurso",
        resource,
        "--sha256",
        digest,
        "--saida",
        str(target),
        "--tamanho-bytes",
        "4",
    ]
    result = invoke(args, auth=auth)
    assert result["sha256"] == digest and target.read_bytes() == original
    assert token not in json.dumps(result)
    assert is_private(target)
    invoke(args, auth=auth, expected=2)


def test_oauth_download_rejects_other_audience_before_obtaining_token(tmp_path):
    auth = SimpleNamespace(
        endpoint="https://outro.invalid/mcp", token=lambda: pytest.fail("leu token")
    )
    invoke(
        [
            "transferir",
            "baixar-original-escritorio",
            "--recurso",
            str(uuid4()),
            "--saida",
            str(tmp_path / "novo"),
        ],
        auth=auth,
        expected=2,
    )


def _png():
    buffer = BytesIO()
    Image.new("RGB", (2, 2), "green").save(buffer, "PNG")
    return buffer.getvalue()


def test_portal_upload_and_logo_select_correct_official_transfer(monkeypatch, tmp_path):
    calls = []

    logo = _png()
    (tmp_path / "logo.png").write_bytes(logo)

    def transfer(args, origin):
        assert origin == "https://api.firmaos.com.br"
        if args.acao == "enviar-logotipo":
            assert args.sha256 == hashlib.sha256(logo).hexdigest()
            assert args.tamanho_bytes == len(logo)
        calls.append((args.perfil, args.acao))
        return {"ok": True}

    monkeypatch.setattr(private.access, "transfer_file", transfer)
    (tmp_path / "sessao").write_text(SESSION)
    set_access((tmp_path / "sessao"), 0o600)
    invoke(
        [
            "transferir",
            "enviar-arquivo",
            "--item",
            str(uuid4()),
            "--reserva",
            str(uuid4()),
            "--origem-arquivo",
            str(tmp_path / "arquivo.pdf"),
            "--confirmar",
        ],
        credential=tmp_path / "token.privado",
    )
    invoke(
        [
            "transferir",
            "enviar-logotipo",
            "--office-id",
            str(uuid4()),
            "--sessao",
            str(tmp_path / "sessao"),
            "--origem-arquivo",
            str(tmp_path / "logo.png"),
            "--confirmar",
        ]
    )
    assert calls == [("portal", "enviar-arquivo"), ("escritorio", "enviar-logotipo")]


def test_portal_transfer_requires_correct_credential_in_private_file(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("fmos_pmt_" + "x" * 43)
    set_access(token, 0o644)
    monkeypatch.setattr(
        private.access, "_portal_transfer", lambda *_: pytest.fail("usou credencial")
    )
    output = invoke(
        [
            "transferir",
            "baixar-entrega",
            "--recurso",
            str(uuid4()),
            "--saida",
            str(tmp_path / "out"),
        ],
        credential=token,
        expected=4,
    )
    assert "fmos_pmt_" not in output


@pytest.mark.parametrize("dry", [True, False])
def test_branding_requires_owner_session_even_with_office_id(tmp_path, dry):
    error = invoke(
        [
            "transferir",
            "enviar-logotipo",
            "--office-id",
            str(uuid4()),
            "--origem-arquivo",
            str(tmp_path / "logo.png"),
            "--confirmar",
        ],
        dry=dry,
        expected=2,
    )
    assert "sessão do titular" in error


def test_private_crm_target_redaction_and_explicit_consent(tmp_path, monkeypatch):
    interactive(monkeypatch)
    args = [
        "destino-teste",
        "autorizar",
        "--sessao",
        str(tmp_path / "session"),
        "--canal",
        str(uuid4()),
        "--versao",
        "1",
        "--escritorio",
        str(uuid4()),
    ]
    assert invoke(args, dry=True)["simulacao"]
    assert "--confirmar" in invoke(args, expected=2)
    monkeypatch.setattr(private.access, "read_session", lambda _: SESSION)
    phone = "+5511999999999"
    monkeypatch.setattr(private.access, "private_input", lambda *_: phone)
    sent = []

    def request(origin, path, token, method, body, *, office_id):
        assert path.endswith("/private-target") and token == SESSION and method == "POST"
        assert str(office_id) == args[-1]
        sent.append(body)
        if body.get("revoke"):
            return {"revoked": True}
        return {"target_id": str(uuid4()), "expires_at": "2026-12-31", "to": phone}

    monkeypatch.setattr(private.access, "request_api", request)
    monkeypatch.setattr(private.click, "confirm", lambda *a, **kw: False)
    invoke([*args, "--confirmar"], expected=1)
    assert not sent
    monkeypatch.setattr(private.click, "confirm", lambda *a, **kw: True)
    result = invoke([*args, "--confirmar"])
    assert phone not in str(result)
    assert sent[0]["to"] == phone and sent[0]["consent"]
    assert invoke(
        [args[0], "revogar", *args[2:], "--destino", result["target_id"], "--confirmar"]
    ) == {"revoked": True}
    assert "to" not in sent[-1]


@pytest.fixture
def portal_credential(tmp_path):
    credential = tmp_path / "portal.token"
    credential.write_text("fmos_pmt_" + "s" * 43)
    set_access(credential, 0o600)
    return credential


@pytest.mark.parametrize("issue", ["hash", "size", None])
def test_portal_upload_verifies_exact_bytes_before_sending(
    monkeypatch, tmp_path, portal_credential, issue
):
    original = b"%PDF-1.7\nsynthetic\n%%EOF\n"
    source = tmp_path / "documento.pdf"
    source.write_bytes(original)
    requests = []

    def transfer(origin, path, token, method, data, mime):
        requests.append((method, data, mime))
        receipt = {
            "id": str(uuid4()),
            "status": "pending_review",
            "submitted_at": "2026-12-01T00:00:00Z",
        }
        response = BytesIO(json.dumps(receipt).encode())
        response.status = 201
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(private.access, "_portal_transfer", transfer)
    args = [
        "transferir",
        "enviar-arquivo",
        "--item",
        str(uuid4()),
        "--reserva",
        str(uuid4()),
        "--origem-arquivo",
        str(source),
        "--confirmar",
        "--tamanho-bytes",
        "1" if issue == "size" else str(len(original)),
        "--sha256",
        "0" * 64 if issue == "hash" else hashlib.sha256(original).hexdigest(),
    ]
    invoke(args, credential=portal_credential, dry=True, expected=2 if issue else 0)
    assert requests == []
    invoke(args, credential=portal_credential, expected=4 if issue else 0)
    assert requests == ([] if issue else [("PUT", original, "application/pdf")])


@pytest.mark.parametrize("size", [1, 4])
def test_portal_download_matches_confirmed_size(monkeypatch, tmp_path, portal_credential, size):
    def download(origin, path, token, method):
        response = BytesIO(b"test")
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/octet-stream"
        response.headers["Content-Length"] = "4"
        return response

    monkeypatch.setattr(private.access, "_portal_transfer", download)
    output = tmp_path / "arquivo"
    invoke(
        [
            "transferir",
            "baixar-entrega",
            "--recurso",
            str(uuid4()),
            "--saida",
            str(output),
            "--tamanho-bytes",
            str(size),
            "--sha256",
            hashlib.sha256(b"test").hexdigest(),
        ],
        credential=portal_credential,
        expected=0 if size == 4 else 4,
    )
    if size == 4:
        assert output.read_bytes() == b"test"
    else:
        assert not output.exists()


@pytest.mark.parametrize(
    "name,content,options",
    [
        ("ausente.png", None, []),
        ("vazio.jpg", b"", []),
        ("logo.png", b"texto", []),
        ("truncado.png", b"\x89PNG\r\n\x1a\n", []),
        ("truncado.jpg", b"\xff\xd8\xff", []),
        ("logo.txt", b"texto", []),
        ("logo.png", b"\x89PNG\r\n\x1a\nexemplo", ["--sha256", "0" * 64]),
        ("logo.png", b"\x89PNG\r\n\x1a\nexemplo", ["--tamanho-bytes", "1"]),
        ("grande.png", b"\x89PNG\r\n\x1a\n", []),
    ],
)
def test_logo_preview_validates_bytes_without_session(
    tmp_path, monkeypatch, name, content, options
):
    def forbidden(*args):
        pytest.fail("unexpected session or transfer")

    monkeypatch.setattr(private, "read_session", forbidden)
    monkeypatch.setattr(private.access, "transfer_file", forbidden)
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
        if name == "grande.png":
            with path.open("ab") as f:
                f.truncate(10 * 1024 * 1024 + 1)
    args = [
        "transferir",
        "enviar-logotipo",
        "--office-id",
        str(uuid4()),
        "--sessao",
        str(tmp_path / "absent"),
        "--origem-arquivo",
    ]
    invoke([*args, str(path), *options], dry=True, expected=2)
    invoke([*args, str(path), *options, "--confirmar"], expected=2)
    good = tmp_path / "control.png"
    data = _png()
    good.write_bytes(data)
    result = invoke(
        [
            *args,
            str(good),
            "--sha256",
            hashlib.sha256(data).hexdigest(),
            "--tamanho-bytes",
            str(len(data)),
        ],
        dry=True,
    )
    assert result["simulacao"] and result["exige_confirmacao"]

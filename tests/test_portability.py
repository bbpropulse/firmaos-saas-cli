"""Cross-platform local files and machine-readable health checks."""

import json
import os
from types import SimpleNamespace

import httpx
import pytest
from file_permissions import is_private, set_access

from cli_anything.firmaos import firmaos_cli, history_upload
from cli_anything.firmaos.auth import Auth
from cli_anything.firmaos.batch_receipts import _save
from cli_anything.firmaos.core.statements import read_statement
from cli_anything.firmaos.terminal import hosted_mcp_access as access


def test_private_roundtrip_and_atomic_updates(tmp_path):
    path = tmp_path / "sessão com espaços.json"
    with access.private_output(path) as output:
        output.write(b"first")
    assert is_private(path) and access._read_private_file(path) == "first"
    with pytest.raises(FileExistsError), access.private_output(path):
        pytest.fail("overwrote existing file")
    _save(path, {"status": "ok"})
    assert is_private(path) and json.loads(path.read_bytes()) == {"status": "ok"}
    set_access(path, 0o644)
    assert not access.is_private_file(path)
    with pytest.raises((ValueError, OSError)):
        access._read_private_file(path)
    assert list(tmp_path.iterdir()) == [path]


def test_platform_readers(tmp_path):
    statement = tmp_path / "extrato.csv"
    data = b"data,valor\r\n2026-01-01,123.00\r\n"
    statement.write_bytes(data)
    for mode in (True, False):
        assert read_statement(statement, None, mcp=mode)[0] == data
    link = tmp_path / "dados"
    with access.private_output(link) as h:
        h.write(b"example")
    assert history_upload._read_link(link) == "example"
    image = tmp_path / "logotipo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nexample")
    options = SimpleNamespace(origem_arquivo=image, sha256=None, tamanho_bytes=None)
    assert access._branding_payload(options)[0] == image.read_bytes()
    assert access._portal_payload(image)[0] == image.read_bytes()


def test_missing_posix_flags(monkeypatch, tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"123")
    for key in ("O_NOFOLLOW", "O_NONBLOCK"):
        monkeypatch.delattr(os, key, raising=False)
    with os.fdopen(access.open_input(path), "rb") as incoming:
        assert incoming.read() == b"123"


@pytest.mark.parametrize("body", [[], None, "healthy", 1, {}])
def test_diagnostic_preserves_json_on_invalid_health(body, monkeypatch, capsys):
    def client(_):
        transport = httpx.MockTransport(lambda _r: httpx.Response(200, content=json.dumps(body)))
        return httpx.Client(base_url="https://test.invalid", transport=transport)

    monkeypatch.setattr(Auth, "_client", client)
    monkeypatch.setattr(firmaos_cli, "_discovery", lambda *_: None)
    assert firmaos_cli.run(["--json", "diagnostico"]) == 5
    assert json.loads(capsys.readouterr().err)["codigo"] == 5

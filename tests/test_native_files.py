import hashlib
import json
from uuid import uuid4

import pytest
from click.testing import CliRunner
from file_permissions import is_private

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos import native_downloads as files
from cli_anything.firmaos import native_session

OFFICE = str(uuid4())
RECORD = str(uuid4())


@pytest.fixture
def download(monkeypatch, tmp_path):
    monkeypatch.setattr(native_session, "read_session", lambda path: "synthetic")

    def run(path, output, *args, method="GET"):
        return CliRunner().invoke(
            entry.cli,
            [
                "--json",
                "api",
                "executar",
                method,
                path,
                "--sessao",
                str(tmp_path / "session"),
                "--escritorio",
                OFFICE,
                "--saida",
                str(output),
                *args,
            ],
        )

    return run


@pytest.mark.parametrize(
    "error",
    [None, "hash", "missing", "length", "empty", "oversized", "encoding", "media", "partial"],
)
def test_statement(download, tmp_path, httpx_mock, error):
    data = b"" if error == "empty" else b"ofx ficticio"
    headers = {
        "Content-Type": "application/octet-stream",
        "X-Content-SHA256": hashlib.sha256(data).hexdigest(),
    }
    if error == "hash":
        headers["X-Content-SHA256"] = "0" * 64
    if error == "missing":
        del headers["X-Content-SHA256"]
    if error in ("length", "oversized"):
        headers["Content-Length"] = str(10 * 1024**2 + 1 if error == "oversized" else len(data) + 1)
    if error == "media":
        headers["Content-Type"] = "text/html"
    if error == "encoding":
        headers["Content-Encoding"] = "other"
    httpx_mock.add_response(
        status_code=206 if error == "partial" else 200, content=data, headers=headers
    )
    output = tmp_path / "extrato.ofx"
    result = download(files.STATEMENT, output, "--rota", f"import_id={RECORD}")
    if error:
        assert result.exit_code == 4 and not output.exists(), result.output
    else:
        assert result.exit_code == 0 and output.read_bytes() == data, result.output
        assert is_private(output)
        assert json.loads(result.output)["sha256"] == headers["X-Content-SHA256"]


@pytest.mark.parametrize("sales", [False, True])
@pytest.mark.parametrize("error", [None, "wrong_mime", "empty", "html", "invalid"])
def test_report(sales, error, download, tmp_path, httpx_mock):
    from io import BytesIO
    from zipfile import ZipFile

    from cli_anything.firmaos import crm_csv

    path = tmp_path / "relatorio"
    if sales:
        media = "text/csv; charset=utf-8"
        data = (
            ";".join(crm_csv.SALES) + "\r\n" + RECORD + ";1;E01;Etapa;Ganho;10;A;B;C\r\n"
        ).encode("utf-8-sig")
        body = {"mode": "selection", "revision": 1, "items": [{"id": RECORD, "revision": 1}]}
        opts = ["--rota", "environment=training", "--corpo", json.dumps(body), "--confirmar"]
    else:
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        out = BytesIO()
        with ZipFile(out, "w") as book:
            for item in ("[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"):
                book.writestr(item, b"<xml/>")
        data = out.getvalue()
        opts = ["--rota", "report_id=" + RECORD]
    if error == "wrong_mime":
        media = "text/html"
    if error == "empty":
        data = b""
    if error == "html":
        data = b"<html>oops</html>"
    if error == "invalid":
        data = data[: len(data) // 2]
    httpx_mock.add_response(content=data, headers={"content-type": media})
    result = download(
        files.SALES if sales else files.REPORT, path, *opts, method="POST" if sales else "GET"
    )
    if error:
        assert result.exit_code == 4 and not path.exists(), result.output
    else:
        assert result.exit_code == 0 and path.read_bytes() == data, result.output


@pytest.mark.parametrize("evidence", [False, True])
@pytest.mark.parametrize(
    "error",
    [None, "host", "mismatch", "redirect", "size", "mime", "wrong_file", "digest", "traversal"],
)
def test_signed_document(evidence, error, tmp_path, download, httpx_mock):
    from cli_anything.firmaos import native_originals as originals

    params = ["--rota", "document_id=" + RECORD]
    path = tmp_path / "entrega.pdf"
    process_id = str(uuid4())
    if evidence:
        params += ["--filtro", "client_id=" + OFFICE, "--filtro", "process_id=" + process_id]
    url = f"https://{originals._HOST}/storage/v1/object/sign/documents/{OFFICE}/office/docs/arquivo.pdf?token=temporary"
    if error == "host":
        url = url.replace(originals._HOST, "example.invalid")
    if error == "traversal":
        url = url.replace("/docs/", "/%2E%2E/")
    link = {"filename": "doc.pdf", "download_url": url, "mime_type": "application/pdf"}
    if error == "mismatch":
        link["process_id" if evidence else "document_id"] = str(uuid4())
    httpx_mock.add_response(json=link, headers={"set-cookie": "office=only_here; Path=/"})
    data = b"%PDF-1.7\n%%EOF"
    if error not in ("host", "mismatch", "traversal"):
        hdr = {"content-type": "application/pdf"}
        if error == "size":
            hdr["Content-Length"] = "800"
        if error == "mime":
            hdr["Content-Type"] = "text/html"
        if error == "digest":
            hdr["X-Content-SHA256"] = "0" * 64
        if error == "redirect":
            hdr["Location"] = "https://example.invalid"
        httpx_mock.add_response(
            url=url,
            content=b"{}" if error == "wrong_file" else data,
            headers=hdr,
            status_code=302 if error == "redirect" else 200,
        )
    result = download(originals.EVIDENCE if evidence else originals.DOCUMENT, path, *params)
    assert "temporary" not in result.output
    requests = httpx_mock.get_requests()
    if error:
        assert result.exit_code == 4 and not path.exists(), result.output
        assert len(requests) == (1 if error in ("host", "mismatch", "traversal") else 2)
    else:
        assert result.exit_code == 0 and path.read_bytes() == data, result.output
        assert is_private(path)
        receipt = json.loads(result.output)
        assert receipt["sha256"] == hashlib.sha256(data).hexdigest()
        assert receipt["document_id"] == RECORD
        assert "authorization" in requests[0].headers
        for name in ("authorization", "x-office-id", "cookie"):
            assert name not in requests[1].headers
        if evidence:
            assert requests[0].url.params["process_id"] == receipt["process_id"] == process_id
            assert requests[0].url.params["client_id"] == receipt["client_id"] == OFFICE


def test_native_pipeline_csv(download, tmp_path, httpx_mock):
    from cli_anything.firmaos.crm_csv import PIPELINE

    csv = ";".join(PIPELINE) + "\r\n"
    httpx_mock.add_response(json={"csv": csv, "total": 2})
    path = tmp_path / "funil.csv"
    result = download(
        files.PIPELINE,
        path,
        "--confirmar",
        "--corpo",
        '{"board_view":"Comercial","offset":2}',
        method="POST",
    )
    assert result.exit_code == 0 and path.read_bytes() == csv.encode("utf-8-sig"), result.output
    assert json.loads(result.output)["total"] == 2
    assert json.loads(result.output)["exportados"] == 0


PORTAL_ROUTES = [
    (
        "/api/v1/hosted-client-portal/{slug}/documents/{document_id}/download",
        ("slug=exemplo", f"document_id={RECORD}"),
    ),
    (
        "/api/v1/hosted-client-portal/{slug}/document-submissions/{submission_id}/download",
        ("slug=exemplo", f"submission_id={RECORD}"),
    ),
    (
        "/api/v1/office/clients/{client_id}/hosted-portal/document-submissions/{submission_id}/download",
        (f"client_id={OFFICE}", f"submission_id={RECORD}"),
    ),
]


@pytest.mark.parametrize(("path", "params"), PORTAL_ROUTES)
def test_portal_download_requires_destination_before_auth(path, params, monkeypatch):
    monkeypatch.setattr(native_session, "read_session", lambda *_: pytest.fail("session read"))
    command = ["api", "executar", "GET", path, "--sessao", "teste", "--escritorio", OFFICE]
    for key in params:
        command.extend(["--rota", key])
    for options in ([], ["--dry-run"]):
        r = CliRunner().invoke(entry.cli, [*options, *command])
        assert r.exit_code == 2 and "--saida" in r.output
    description = CliRunner().invoke(entry.cli, ["--json", "api", "descrever", "GET", path])
    assert "--saida" in json.loads(description.output)["comando"]


@pytest.mark.parametrize(("path", "params"), PORTAL_ROUTES)
@pytest.mark.parametrize(
    "error",
    [
        None,
        "media",
        "empty",
        "partial",
        "range",
        "small",
        "large",
        "oversized",
        "encoding",
        "html",
        "hash",
    ],
)
def test_portal_validates_the_entire_response(path, params, error, tmp_path, download, httpx_mock):
    data = b"%PDF-1.7\n%%EOF\n"
    headers = {"Content-Type": "application/octet-stream"}
    if error == "media":
        headers["Content-Type"] = "text/html"
    if error == "html":
        data = b"\xef\xbb\xbf <!DOCTYPE HTML><html>Erro</html>"
    if error == "empty":
        data = b""
    if error == "range":
        headers["Content-Range"] = "bytes 0-14/30"
    if error == "small":
        headers["Content-Length"] = str(len(data) - 1)
    if error == "large":
        headers["Content-Length"] = str(len(data) + 1)
    if error == "oversized":
        headers["Content-Length"] = str(50 * 1024**2 + 1)
    if error == "encoding":
        headers["Content-Encoding"] = "other"
    if error == "hash":
        headers["X-Content-SHA256"] = "a" * 64
    httpx_mock.add_response(
        status_code=206 if error == "partial" else 200, headers=headers, content=data
    )
    target = tmp_path / "portal.pdf"
    result = download(path, target, "--rota", params[0], "--rota", params[1])
    assert httpx_mock.get_requests()[0].headers["Accept-Encoding"] == "identity"
    if error:
        assert result.exit_code == 4 and not target.exists(), result.output
    else:
        assert result.exit_code == 0 and target.read_bytes() == data, result.output
        assert is_private(target)
        receipt = json.loads(result.stdout)
        assert receipt["bytes"] == len(data)
        assert receipt["sha256"] == hashlib.sha256(data).hexdigest()
        assert receipt["sha256_origem"] == "calculado_localmente"

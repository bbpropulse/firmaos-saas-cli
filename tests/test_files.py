"""Exercise temporary GED storage, replay and authenticated download boundaries."""

import base64
import hashlib
import json
import os
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from file_permissions import create_link, is_private

from cli_anything.firmaos import files


@pytest.fixture
def transport():
    @click.group()
    def cli():
        pass

    files.register(cli)

    class Office:
        def __init__(self):
            self.calls, self.uploads, self.parts = [], {}, {}
            self.office = str(uuid4())
            self.responses = {}
            self.auth = SimpleNamespace(endpoint=files._OFFICE_MCP, token=lambda: "fixture")

        def call(self, name, args):
            if name == "consultar_escritorio_atual":
                return {"escritorio_id": self.office}
            self.calls.append((name, args))
            if name in self.responses:
                return self.responses[name]
            if name == "preparar_envio_documento":
                total = (args["file_size"] + files._PART - 1) // files._PART
                meta = self.uploads.setdefault(
                    args["request_id"],
                    {
                        "upload_id": str(uuid4()),
                        "sha256": args["sha256"],
                        "file_size": args["file_size"],
                        "part_size": files._PART,
                        "total_parts": total,
                        "missing_parts": list(range(1, total + 1)),
                    },
                )
                if "content_base64" in args:
                    content = base64.b64decode(args["content_base64"], validate=True)
                    assert hashlib.sha256(content).hexdigest() == args["sha256"]
                    meta["missing_parts"] = []
            elif name == "enviar_parte_documento":
                meta = next(v for v in self.uploads.values() if v["upload_id"] == args["upload_id"])
                data = base64.b64decode(args["content_base64"], validate=True)
                assert len(data) <= files._PART
                assert hashlib.sha256(data).hexdigest() == args["sha256"]
                self.parts[args["part_number"]] = data
                meta["missing_parts"].remove(args["part_number"])
            elif name == "processa_submit_batch":
                assert args["operation_id"] == "v1.documents.complete_mcp_upload"
                assert args["prepare"] is True
                ids = [str(uuid4()) for _ in args["items"]]
                return {
                    "operation_id": args["operation_id"],
                    "items": [
                        {
                            "status": "pending",
                            "approval_id": ids[index],
                            "idempotency_key": row["idempotency_key"],
                            "index": index,
                        }
                        for index, row in enumerate(args["items"])
                    ],
                    "approval_batches": [{"approval_ids": ids, "channel": "chat"}],
                }
            else:
                pytest.fail(name)
            if meta.get("status") == "completed":
                return meta
            status = "receiving" if meta["missing_parts"] else "ready"
            return {**meta, "status": status, "missing_parts": meta["missing_parts"].copy()}

        def run(self, args, *, data=None, dry=False, code=0):
            result = CliRunner().invoke(
                cli,
                ["ged", *args],
                input=data,
                obj={
                    "client": lambda: self,
                    "emit": lambda result: click.echo(json.dumps(result)),
                    "json": True,
                    "dry_run": dry,
                },
            )
            assert result.exit_code == code, (result.output[-700:], result.exception)
            self.stdout = result.stdout
            return json.loads(result.output) if not code else result.output

    return Office()


@pytest.mark.parametrize("size", [1, files._PART, files._PART + 1, files._PART * 3 + 127])
def test_use_inline_or_separate_sha256_checked_parts(transport, tmp_path, size):
    path = tmp_path / "amostra.pdf"
    path.write_bytes(os.urandom(size))
    args = ["enviar", str(path), "--confirmar"]
    report = transport.run(args)
    assert report["counts"] == {"pending": 1}
    assert report["approval_batches"][0]["channel"] == "chat"
    assert all(len(json.dumps(args).encode()) < 524288 for _, args in transport.calls)
    assert transport.calls[0][1]["dados"] == {"name": "amostra", "filename": "amostra.pdf"}
    if size <= files._PART:
        assert "content_base64" in transport.calls[0][1] and not transport.parts
    else:
        assert "content_base64" not in transport.calls[0][1]
        assert b"".join(transport.parts.values()) == path.read_bytes()
    assert not any("decide" in tool for tool, _ in transport.calls)
    transport.calls.clear()
    assert transport.run(args)["uploads"][0]["request_id"] == report["uploads"][0]["request_id"]
    assert [name for name, _ in transport.calls] == [
        "preparar_envio_documento",
        "processa_submit_batch",
    ]


def test_replay_only_requests_missing_parts(transport, tmp_path, monkeypatch):
    path = tmp_path / "arquivo.pdf"
    path.write_bytes(os.urandom(files._PART * 2 + 7))
    original = transport.call

    def interrupt(name, args):
        if args.get("part_number") == 2:
            raise click.ClickException("Interrompido")
        return original(name, args)

    monkeypatch.setattr(transport, "call", interrupt)
    args = ["enviar", str(path), "--somente-enviar", "--confirmar"]
    assert "retomar" in transport.run(args, code=1)
    assert list(transport.parts) == [1]
    interrupted = json.loads(transport.stdout)
    assert interrupted["interrupted"] and interrupted["next_item"] == 1
    assert interrupted["active_upload"]["missing_parts"] == [2, 3]
    assert json.loads(Path(interrupted["receipt_file"]).read_text()) == interrupted
    monkeypatch.setattr(transport, "call", original)
    transport.calls.clear()
    result = transport.run(args)
    assert result["uploads"][0]["status"] == "ready"
    assert [a["part_number"] for _, a in transport.calls if "part_number" in a] == [2, 3]


def test_manifest_uses_relative_paths_and_prepares_one_review_per_group(transport, tmp_path):
    manifest = tmp_path / "arquivos.jsonl"
    lines = []
    for index in range(102):
        path = tmp_path / f"arquivo-{index}.pdf"
        path.write_bytes(b"pdf-simulado")
        lines.append(json.dumps({"arquivo": path.name, "dados": {"client_id": str(uuid4())}}))
    manifest.write_text("\n".join(lines), encoding="utf-8")
    args = ["lote", str(manifest), "--confirmar"]
    assert transport.run(args, dry=True)["batch_sizes"] == [100, 2]
    assert not transport.calls
    for size, remaining in [(100, 2), (2, 0)]:
        report = transport.run(args)
        assert report["office_id"] == transport.office
        assert report["phase"] == "awaiting_approval" and report["remaining"] == remaining
        assert report["next_item"] == (101 if remaining else None)
        assert len(transport.uploads) == 102 - remaining
        assert [len(group["approval_ids"]) for group in report["approval_batches"]] == [size]
        assert "content_base64" not in json.dumps(report)
        receipt = Path(report["receipt_file"])
        assert json.loads(receipt.read_text()) == report
        assert is_private(receipt)
        for value in transport.uploads.values():
            if "document_id" not in value:
                value.update(status="completed", document_id=str(uuid4()))
    assert transport.run(args)["phase"] == "completed"
    assert sum(name == "processa_submit_batch" for name, _ in transport.calls) == 2
    assert not any("decide" in name for name, _ in transport.calls)


def test_manifest_stdin_and_dry_run_do_not_write(transport, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "envio.pdf").write_bytes(b"pdf")
    document = str(uuid4())
    result = transport.run(["lote", "-"], data='{"arquivo":"envio.pdf"}', dry=True)
    assert result["dry_run"] and result["uploads"][0]["parts"] == 1
    response = transport.run(["baixar", document, "--saida", "amostra.pdf"], dry=True)
    assert response["dry_run"] and not (tmp_path / "amostra.pdf").exists()
    assert not transport.calls


@pytest.mark.parametrize("bad", ["../local.pdf", "/local.pdf", "link.pdf", "vazio.pdf"])
def test_rejects_unsafe_manifest_before_any_upload(transport, tmp_path, bad):
    (tmp_path / "local.pdf").write_bytes(b"123")
    if bad == "link.pdf":
        create_link(tmp_path / "link.pdf", tmp_path / "local.pdf")
    (tmp_path / "vazio.pdf").write_bytes(b"")
    manifest = tmp_path / "lista.json"
    manifest.write_text(json.dumps([{"arquivo": "local.pdf"}, {"arquivo": bad}]))
    transport.run(["lote", str(manifest), "--confirmar"], code=2)
    assert not transport.calls


def test_no_request_before_confirmation_and_sha256_check(transport, tmp_path):
    doc = tmp_path / "local.pdf"
    doc.write_bytes(b"123")
    transport.run(["enviar", str(doc)], code=2)
    manifest = tmp_path / "lista.json"
    manifest.write_text(json.dumps([{"arquivo": doc.name, "sha256": "a" * 64}]))
    transport.run(["lote", str(manifest), "--confirmar"], code=2)
    assert not transport.calls


def _download_fixture(transport, content):
    document = str(uuid4())
    sha = hashlib.sha256(content).hexdigest()
    url = f"{files._OFFICE_MCP}/files/office-originals/{document}"
    plan = {
        "document_id": document,
        "tamanho_bytes": len(content),
        "sha256": sha,
        "download_url": url,
    }
    transport.responses["baixar_original_do_documento"] = plan
    return plan


def _fake_original(monkeypatch, plan, data, status=200):
    calls = []

    def get(origin, path, token, method):
        assert origin + path == plan["download_url"]
        assert token == "fixture" and method == "GET"
        calls.append(path)
        response = BytesIO(data)
        response.status = status
        response.headers = Message()
        response.headers["Content-Type"] = "application/octet-stream"
        response.headers["X-Content-SHA256"] = plan["sha256"]
        response.headers["Content-Length"] = str(plan["tamanho_bytes"])
        return response

    monkeypatch.setattr(files.access, "_portal_transfer", get)
    return calls


def test_original_has_exact_destination_and_hash_and_is_never_overwritten(
    transport, tmp_path, monkeypatch
):
    content = b"pdf" * 1024
    plan = _download_fixture(transport, content)
    path = tmp_path / "saida.pdf"
    calls = _fake_original(monkeypatch, plan, content)
    args = ["baixar", plan["document_id"], "--saida", str(path)]
    assert transport.run(args)["sha256"] == plan["sha256"]
    assert path.read_bytes() == content and (is_private(path))
    transport.run(args, code=2)
    assert len(transport.calls) == len(calls) == 1


@pytest.mark.parametrize("case", ["wrong_host", "redirect", "checksum", "truncated"])
def test_failed_download_does_not_follow_redirect_or_leave_output(
    transport, tmp_path, monkeypatch, case
):
    content = b"documento"
    plan = _download_fixture(transport, content)
    if case == "wrong_host":
        plan["download_url"] = "https://wrong.invalid/mcp"
    calls = _fake_original(
        monkeypatch,
        plan,
        content[:2] if case == "truncated" else b"DOCUMENTO",
        302 if case == "redirect" else 200,
    )
    transport.run(["baixar", plan["document_id"], "--saida", str(tmp_path / "out")], code=1)
    assert len(calls) == (0 if case == "wrong_host" else 1)
    assert not list(tmp_path.iterdir())


def test_ged_quota_tracks_bytes_and_honors_other_reservations(transport, tmp_path, monkeypatch):
    rows = []
    for index in range(3):
        path = tmp_path / f"{index}.pdf"
        path.write_bytes(b"12345")
        rows.append({"arquivo": path.name})
    manifest = tmp_path / "doc.json"
    manifest.write_text(json.dumps(rows))
    args = ["lote", str(manifest), "--confirmar"]
    monkeypatch.setattr(files, "_MAX_PENDING_BYTES", 10)
    assert transport.run(args, dry=True)["batch_sizes"] == [2, 1]
    first = transport.run(args)
    assert first["counts"] == {"pending": 2}
    assert first["next_item"] == 3
    assert len(transport.uploads) == 2
    transport.uploads.clear()
    original = transport.call

    def refuse(name, args):
        if name == "preparar_envio_documento" and transport.uploads:
            raise click.ClickException(
                "HTTP 429. O GED aceita até 100 arquivos pendentes e 1.000 MiB por vez."
            )
        return original(name, args)

    monkeypatch.setattr(transport, "call", refuse)
    result = transport.run(args)
    assert result["counts"] == {"pending": 1}
    assert result["remaining"] == 2 and result["next_item"] == 2
    assert result["phase"] == "awaiting_approval"
    transport.calls.clear()
    transport.run(args, code=1)
    assert not transport.calls
    assert json.loads(transport.stdout)["next_item"] == 1


def test_generic_rate_limit_preserves_receipt_without_new_calls(transport, tmp_path, monkeypatch):
    for name in ["a", "b"]:
        (tmp_path / name).write_text("texto privado")
    manifest = tmp_path / "manifest.json"
    manifest.write_text('[{"arquivo":"a"},{"arquivo":"b"}]')
    original = transport.call

    def refuse(name, args):
        if name == "preparar_envio_documento" and transport.uploads:
            raise click.ClickException("HTTP 429. Limite de chamadas atingido.")
        return original(name, args)

    monkeypatch.setattr(transport, "call", refuse)
    receipt = tmp_path / "progresso.json"
    transport.run(["lote", str(manifest), "--confirmar", "--recibo", str(receipt)], code=1)
    report = json.loads(receipt.read_text())
    assert report["interrupted"] and len(report["uploads"]) == 1
    assert report["next_item"] == 2
    assert not report["batches"]
    assert "texto privado" not in receipt.read_text()
    assert json.loads(transport.stdout) == report


@pytest.mark.parametrize(
    "invalid",
    [
        {"client_id": "abc"},
        {"process_id": "1234"},
        {"service_id": 1234},
        {"previous_version_id": ""},
        {"legal_category": "wrong"},
        {"type": False},
        {"description": "x" * 4001},
        {"document_date": "2025-02-29"},
        {"document_date": "2026-W04-3"},
        {"document_date": "20260401"},
        {"protocol_at": "not-date"},
        {"status": "sent"},
        {"access_scope": "admin"},
        {"visible_to_client": True},
        {"name": "\x00"},
    ],
)
def test_invalid_metadata_in_later_file_rejected_before_network(transport, tmp_path, invalid):
    (tmp_path / "first").write_text("a")
    (tmp_path / "second").write_text("b")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"arquivo": "first"}, {"arquivo": "second", "dados": invalid}]))
    for dry in [True, False]:
        output = transport.run(["lote", str(manifest), "--confirmar"], dry=dry, code=2)
        assert "Item 2" in output
    assert not transport.calls


def test_document_offset_respects_mcp_limit(transport):
    assert transport.run(["listar", "--inicio", "100000"], dry=True)["dry_run"]
    transport.run(["listar", "--inicio", "100001"], code=2)
    assert not transport.calls

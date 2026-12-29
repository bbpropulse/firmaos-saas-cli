"""CLI 1.5 regressions for shared batch receipts and portable GED uploads."""

import json
import mimetypes
from pathlib import Path
from uuid import UUID

import click
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import batches, files
from cli_anything.firmaos.core.batch_checks import check_batch_result
from cli_anything.firmaos.core.mcp import Failure
from cli_anything.firmaos.terminal.hosted_mcp_access import private_output


def uid(n):
    return str(UUID(int=n))


@pytest.fixture
def command():
    @click.group()
    def cli():
        pass

    batches.register(cli)
    files.register(cli)

    def call(name, args):
        if name == "consultar_escritorio_atual":
            return {"escritorio_id": invoke.office}
        invoke.sent.append((name, args))
        return invoke.backend(name, args)

    def invoke(*args, data=None, dry=False, code=0):
        obj = {
            "dry_run": dry,
            "client": lambda: invoke,
            "emit": lambda value: click.echo(json.dumps(value)),
        }
        out = CliRunner().invoke(cli, args, input=json.dumps(data), obj=obj)
        assert out.exit_code == code, (out.exception, out.output[-500:])
        invoke.last = out
        return json.loads(out.stdout) if out.stdout else None

    invoke.office = uid(1)
    invoke.call = call
    invoke.sent = []
    return invoke


def batch(args, status):
    return {
        "operation_id": args["operation_id"],
        "items": [
            {"index": n, "status": status, "idempotency_key": row["idempotency_key"]}
            for n, row in enumerate(args["items"])
        ],
        "counts": {status: len(args["items"])},
    }


def proposal():
    data = batch(
        {"operation_id": files._COMPLETE, "items": [{"idempotency_key": f"ged.{uid(8)}.finish"}]},
        "pending",
    )
    data["items"][0]["approval_id"] = uid(2)
    data["approval_batches"] = [{"approval_ids": [uid(2)]}]
    return data


@pytest.mark.parametrize("status", ["unknown", "failure", "ERROR", "completed "])
def test_unexpected_status_saves_key_and_stops_before_next_page(command, status):
    command.backend = lambda name, args: batch(args, status)
    report = command(
        "lote",
        "enviar",
        "v1.tasks.create",
        "-",
        "--tamanho",
        "1",
        "--confirmar",
        data=[{"body": {"title": t}} for t in ("Uma", "Outra")],
        code=5,
    )
    assert report["needs_review"] and report["next_item"] == 1 and not report["batches"]
    assert len(command.sent) == 1
    assert report["unconfirmed_keys"] == [command.sent[0][1]["items"][0]["idempotency_key"]]
    assert json.loads(Path(report["receipt_file"]).read_text()) == report


def test_approval_for_individual_identity_review_is_not_grouped():
    result = proposal()
    item = result["items"][0]
    item.update(review_tool="processa_get_approval")
    result.update(operation_id="v1.clients.create", approval_batches=[])
    assert check_batch_result(result, result["operation_id"], [item]) == {"pending": 1}


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r["items"][0].pop("approval_id"),
        lambda r: r["items"][0].update(approval_id=uid(3)),
        lambda r: r["items"][0].update(operation_id="v1.tasks.create"),
        lambda r: r["approval_batches"][0].update(operation_id="v1.tasks.create"),
        lambda r: r.update(approval_batches=[]),
        lambda r: r.update(approval_ids=[uid(3)]),
        lambda r: r["approval_batches"][0]["approval_ids"].append(uid(2)),
        lambda r: r["items"][0].update(status="completed"),
    ],
)
def test_block_mismatched_groups_in_response_and_copied_receipt(command, change):
    record = proposal()
    change(record)
    with pytest.raises(Failure) as failure:
        check_batch_result(record, files._COMPLETE, [{"idempotency_key": f"ged.{uid(8)}.finish"}])
    assert failure.value.exit_code == 5
    command("lote", "revisar", "-", data=record, code=5)
    assert not command.sent


def test_copied_summary_and_live_operation_are_rechecked(command):
    malformed = proposal()
    del malformed["items"][0]["idempotency_key"]
    command("lote", "revisar", "-", data=malformed, code=5)
    record = proposal()
    full = {
        "operation_id": files._COMPLETE,
        "batches": [record],
        "approval_batches": [{"approval_ids": [uid(3)]}],
    }
    command("lote", "revisar", "-", data=full, code=5)
    assert not command.sent
    full["approval_batches"] = record["approval_batches"]
    command.backend = lambda *_: {
        "total": 1,
        "offset": 0,
        "items": [{"id": uid(2)}],
        "operation_id": "v1.tasks.create",
        "manifest_digest": "a" * 64,
    }
    command("lote", "revisar", "-", data=full, code=5)
    assert len(command.sent) == 1 and not command.last.stdout


@pytest.mark.parametrize("external", [True, False])
def test_overlapping_client_send_cannot_take_last_row(command, tmp_path, external):
    cmd = ["lote", "enviar", "v1.clients.create", "-", "--confirmar", "--justificativa"]
    rows = [{"body": {"name": f"Cliente {i}"}} for i in range(101)]

    def send(name, args):
        if len(command.sent) == 1:
            command(*cmd, "Motivo alternativo de exemplo", data=rows[-1], code=2)
            assert "em andamento" in command.last.stderr
        return batch(args, "completed")

    command.backend = send
    extra = ["--recibo", str(tmp_path / "externo.json")] if external else []
    command(*cmd, "Justificativa de teste", *extra, data=rows)
    assert [len(args["items"]) for _, args in command.sent] == [100, 1]
    command(*cmd, "Motivo alternativo de exemplo", data=rows[-1], code=2)
    assert len(command.sent) == 2


def ready(args):
    return {
        "status": "ready",
        "upload_id": uid(8),
        "missing_parts": [],
        "total_parts": 1,
        **{k: args[k] for k in ("sha256", "file_size", "part_size")},
    }


def test_portable_ged_resume_validates_plan_before_network(command, tmp_path, monkeypatch):
    path = tmp_path / "anexo.csv"
    path.write_bytes(b"exemplo")
    args = ["ged", "enviar", str(path), "--confirmar", "--somente-enviar"]

    def send(name, params):
        assert name == "preparar_envio_documento"
        return ready(params)

    command.backend = send
    original = command(*args)
    monkeypatch.setenv("FIRMAOS_CLI_HOME", str(tmp_path / "other-machine"))
    monkeypatch.setattr(mimetypes, "guess_type", lambda *_: ("application/vnd.ms-excel", None))
    repeat = command(*args)
    resumed = command(*args, "--retomar", original["receipt_file"])
    assert original["upload_plan"] == repeat["upload_plan"] == resumed["upload_plan"]
    assert original["upload_plan"][0]["mime_type"] == "text/csv"
    assert len({args["request_id"] for _, args in command.sent}) == 1
    command.office = uid(5)
    command(*args, "--retomar", original["receipt_file"], code=1)
    command(*args, "--retomar", original["receipt_file"], "--mime", "text/plain", code=2)
    path.write_bytes(b"outro")
    command(*args, "--retomar", original["receipt_file"], code=2)
    assert len(command.sent) == 3


def test_first_interruption_retains_all_mime_types_and_original_ids(command, tmp_path):
    for n in (1, 2):
        (tmp_path / f"{n}.csv").write_bytes(b"teste")
    path = tmp_path / "manifesto.json"
    entries = [
        {"arquivo": "1.csv", "mime_type": "application/vnd.ms-excel", "request_id": uid(15)},
        {"arquivo": "2.csv"},
    ]
    path.write_text(json.dumps(entries))
    out = tmp_path / "primeira.json"

    def lost(name, args):
        prior = json.loads(out.read_text())
        assert len(prior["upload_plan"]) == 2 and not prior["uploads"]
        raise Failure("Interrupção", 5)

    command.backend = lost
    cmd = ["ged", "lote", str(path), "--somente-enviar", "--confirmar"]
    command(*cmd, "--recibo", str(out), code=5)
    path.write_text(json.dumps([{"arquivo": "1.csv"}, {"arquivo": "2.csv"}]))
    command.backend = lambda _, args: ready(args)
    command(*cmd, "--retomar", str(out))
    assert command.sent[0] == command.sent[1]
    path.write_text(json.dumps(entries[::-1]))
    command(*cmd, "--retomar", str(out), dry=True, code=2)


def test_legacy_resume_requires_original_digest(command, tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes(b"x")
    command.backend = lambda _, args: ready(args)
    args = ["ged", "enviar", str(path), "--confirmar", "--somente-enviar"]
    report = command(*args, "--mime", "application/vnd.ms-excel")
    del report["upload_plan"]
    target = tmp_path / "original.json"
    with private_output(target) as stream:
        stream.write(json.dumps(report).encode())
    command(*args, "--retomar", str(target), code=2)
    command(*args, "--retomar", str(target), "--mime", "application/vnd.ms-excel")
    assert command.sent[0] == command.sent[1]


@pytest.mark.parametrize(
    "reply,code",
    [
        ({"status": "conflict", "http_status": 409}, 1),
        ({"status": "completed", "upload_id": uid(7), "document_id": uid(9)}, 5),
        ({"status": "completed", "upload_id": uid(8)}, 5),
        ({"status": "pending", "approval_id": uid(2)}, 5),
        (
            {
                "status": "completed",
                "upload_id": uid(8),
                "document_id": uid(9),
                "sha256": "a" * 64,
                "file_size": 32,
            },
            0,
        ),
        (
            {
                "status": "completed",
                "replayed": True,
                "result_ids": {"upload_id": uid(8), "document_id": uid(9)},
            },
            0,
        ),
    ],
)
def test_finish_requires_receipt_for_requested_upload(command, reply, code):
    command.backend = lambda *_: reply
    result = command("ged", "concluir", uid(8), "--confirmar", "--aprovacao", uid(2), code=code)
    if code:
        assert f"ged consultar {uid(8)}" in command.last.stderr
    else:
        assert result == reply
    assert len(command.sent) == 1

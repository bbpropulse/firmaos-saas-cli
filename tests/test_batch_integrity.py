"""Regression coverage for the 1.3.0 phone, identity and GED audit findings."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from uuid import UUID

import click
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import batches, files

_ID = str(UUID(int=1))
_DOCUMENT = str(UUID(int=2))
_REASON = "Telefone compartilhado no mesmo domicílio."
_CHANGED = "O telefone é de contato da família."
_REVIEW = "d" * 64
_DATA = b"arquivo local"


@pytest.fixture
def invoke():
    @click.group()
    def cli():
        pass

    batches.register(cli)
    files.register(cli)

    def mcp(tool, arguments):
        if tool == "consultar_escritorio_atual":
            return {"escritorio_id": call.office}
        call.sent.append((tool, arguments))
        if tool == "processa_submit_batch":
            ids = [str(UUID(int=i + 100)) for i in range(len(arguments["items"]))]
            return {
                "approval_batches": [{"approval_ids": ids}] if arguments["prepare"] else [],
                "operation_id": arguments["operation_id"],
                "items": [
                    {
                        "index": index,
                        "idempotency_key": row["idempotency_key"],
                        "status": "pending" if arguments["prepare"] else "completed",
                        **({"approval_id": ids[index]} if arguments["prepare"] else {}),
                    }
                    for index, row in enumerate(arguments["items"])
                ],
            }
        if tool == "processa_decide_approval_chat":
            return {"status": "approved"}
        return call.responses[tool].pop(0)

    def call(*cmd, data=None, dry=False, code=0):
        obj = {
            "dry_run": dry,
            "client": lambda: call,
            "emit": lambda value: click.echo(json.dumps(value)),
        }
        result = CliRunner().invoke(cli, cmd, input=json.dumps(data), obj=obj)
        assert result.exit_code == code, (result.output, result.exception)
        return result

    call.call = mcp
    call.sent = []
    call.responses = {}
    call.office = _ID
    return call


@pytest.mark.parametrize("operation", ["v1.clients.create", "v1.clients.update"])
def test_effective_justification_is_hashed_but_not_repeated_in_payload(invoke, operation):
    path = {"client_id": _ID} if operation.endswith("update") else {}
    rows = [
        {"body": {"name": "A."}},
        {"body": {"name": "B.", "identity_review_token": "referencia"}},
        {"body": {"name": "C.", "identity_review_reason": _REASON}},
        {"body": {"name": "D."}, "idempotency_key": "chave-fornecida"},
        {"body": {"name": "E.", "identity_review_token": None, "identity_review_reason": None}},
    ]
    records = [{**row, "path_parameters": path} for row in rows]
    cmd = ["lote", "enviar", operation, "-", "--preparar", "--justificativa"]
    keys = []
    for reason in [_REASON, _CHANGED, "  " + _REASON + "  "]:
        result = invoke(*cmd, reason, data=records)
        assert reason.strip() not in result.output
        args = invoke.sent[-1][1]
        assert args["identity_review_reason"] == reason.strip()
        assert [r["body"] for r in args["items"]] == [r["body"] for r in records]
        keys.append([row["idempotency_key"] for row in args["items"]])
    assert keys[0] == keys[2]
    assert keys[0][0] != keys[1][0] and keys[0][4] != keys[1][4]
    assert keys[0][1:4] == keys[1][1:4]
    assert keys[0][3] == "chave-fornecida"
    explicit = {"body": {"name": "A.", "identity_review_reason": _REASON}, "path_parameters": path}
    invoke(*cmd[:-1], data=explicit)
    assert invoke.sent[-1][1]["items"][0]["idempotency_key"] == keys[0][0]


@pytest.mark.parametrize("custom", [True, False])
def test_changed_reason_after_execution_requires_review_and_original_key(invoke, tmp_path, custom):
    cmd = ["lote", "enviar", "v1.clients.create", "-", "--confirmar", "--justificativa"]
    row = {"body": {"name": "Nome fictício"}}
    opts = ["--recibo", str(tmp_path / "primeiro.json")] if custom else []
    invoke(*cmd, _REASON, *opts, data=row)
    original = invoke.sent[-1][1]["items"][0]["idempotency_key"]
    invoke(*cmd, _REASON, data=row)
    assert invoke.sent[-1][1]["items"][0]["idempotency_key"] == original
    refused = invoke(*cmd, _CHANGED, data=row, code=2)
    assert "idempotency_key" in refused.output and len(invoke.sent) == 2
    invoke(*cmd, _REASON, data={**row, "idempotency_key": original})
    assert invoke.sent[-1][1]["items"][0]["idempotency_key"] == original
    invoke.office = _DOCUMENT
    invoke(*cmd, _CHANGED, data=row)
    assert invoke.sent[-1][1]["items"][0]["idempotency_key"] != original


def test_v120_default_receipt_retains_legacy_key_for_identical_replay(invoke):
    operation = "v1.clients.create"
    old_item = {"body": {"name": "Exemplo local"}, "path_parameters": {}}
    old_key = "cli." + batches.digest([operation, old_item])
    fixed = {
        "operation_id": operation,
        "confirm": True,
        "prepare": False,
        "identity_review_reason": _REASON,
    }
    previous = {
        "office_id": _ID,
        "operation_id": operation,
        "input_digest": batches.digest([fixed, 100, [{**old_item, "idempotency_key": old_key}]]),
        "batches": [{"items": [{"idempotency_key": old_key, "status": "completed"}]}],
    }
    (batches.receipt_directory() / "anterior.json").write_text(json.dumps(previous))
    cmd = ["lote", "enviar", operation, "-", "--confirmar", "--justificativa"]
    invoke(*cmd, _REASON, data=old_item)
    assert invoke.sent[-1][1]["items"][0]["idempotency_key"] == old_key
    invoke(*cmd, _CHANGED, data=old_item, code=2)
    assert len(invoke.sent) == 1


def _identity():
    snapshot = {"review_digest": _REVIEW, "total_visible": 101}
    review = {
        "id": _ID,
        "status": "pending",
        "payload_digest": "a" * 64,
        "payload_preview": {"client_identity_review": {**snapshot, "paged": True}},
        "identity_review_pagination": {"campo_do_cursor": "cursor_token"},
        "chat_approval_phrase": "DECISÃO SINTÉTICA",
    }
    people = [{"client_id": str(UUID(int=i))} for i in range(1, 102)]
    pages = [
        {**snapshot, "offset": 0, "candidates": people[:100], "next_cursor": "continuar"},
        {
            **snapshot,
            "offset": 100,
            "candidates": people[100:],
            "next_cursor": None,
            "completed_review_token": "prova-ficticia",
        },
    ]
    return review, {"approval_id": _ID, "pages": pages}


def _decide(invoke, path, review, proof, **kwargs):
    path.write_text(json.dumps(proof))
    return invoke(
        "aprovacao",
        "decidir",
        "-",
        "--aprovar",
        "--frase",
        review["chat_approval_phrase"],
        "--candidatos",
        str(path),
        data=review,
        **kwargs,
    )


def test_complete_identity_matches_preview_and_passes_only_final_receipt(invoke, tmp_path):
    review, proof = _identity()
    invoke.responses["listar_candidatos_da_conferencia"] = deepcopy(proof["pages"])
    reply = invoke("aprovacao", "candidatos", _ID)
    assert json.loads(reply.output) == proof
    assert invoke.sent[-1][1]["cursor_token"] == "continuar"
    _decide(invoke, tmp_path / "revisao.json", review, proof)
    name, args = invoke.sent[-1]
    assert name == "processa_decide_approval_chat"
    assert args["identity_review_receipt"] == "prova-ficticia"
    assert "candidates" not in args and "cursor_token" not in args


@pytest.mark.parametrize(
    "alter",
    [
        lambda p: p.pop(0),
        lambda p: p.reverse(),
        lambda p: p[0].update(offset=False),
        lambda p: p[1].update(offset=101),
        lambda p: p[1].update(total_visible=100),
        lambda p: p[0].update(review_digest="e" * 64),
        lambda p: p[0]["candidates"].pop(),
        lambda p: p[0].update(next_cursor=None),
        lambda p: p[0].update(completed_review_token="indevido"),
        lambda p: p[1].update(next_cursor="outra"),
        lambda p: p[1].update(completed_review_token=" "),
        lambda p: p[1].update(candidates=p[0]["candidates"][:1]),
        lambda p: p[1].update(candidates=[{"client_id": "abc"}]),
        lambda p: p[1].update(candidates=[]),
    ],
)
def test_incomplete_candidates_block_decision_even_in_preview(invoke, tmp_path, alter):
    review, proof = _identity()
    alter(proof["pages"])
    for dry in (True, False):
        _decide(invoke, tmp_path / "revisao.json", review, proof, dry=dry, code=2)
    assert not invoke.sent


@pytest.mark.parametrize("change", [{"total_visible": 102}, {"review_digest": "f" * 64}])
def test_candidate_snapshot_must_match_individual_approval(invoke, tmp_path, change):
    review, proof = _identity()
    review["payload_preview"]["client_identity_review"].update(change)
    _decide(invoke, tmp_path / "revisao.json", review, proof, code=2)
    assert not invoke.sent


def _complete(data=_DATA):
    return {
        "status": "completed",
        "upload_id": _ID,
        "document_id": _DOCUMENT,
        "file_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _replay():
    return {
        "status": "completed",
        "result_ids": {"upload_id": _ID, "document_id": _DOCUMENT},
        "replayed": True,
    }


def _upload(invoke, tmp_path, state, *, code=0, data=_DATA):
    path = tmp_path / "teste.pdf"
    path.write_bytes(data)
    invoke.responses["preparar_envio_documento"] = [state]
    result = invoke("ged", "enviar", str(path), "--confirmar", code=code)
    report = json.loads(result.stdout)
    if code:
        assert report["interrupted"] and report["needs_review"]
        assert report["phase"] == "uploading" and not report["uploads"]
        assert json.loads(Path(report["receipt_file"]).read_text()) == report
    return report


@pytest.mark.parametrize("replay", [True, False])
def test_ged_matches_complete_receipt_even_after_id_only_replay(invoke, tmp_path, replay):
    invoke.responses["consultar_envio_documento"] = [_complete()]
    report = _upload(invoke, tmp_path, _replay() if replay else _complete())
    assert report["phase"] == "completed"
    assert report["uploads"][0]["sha256"] == _complete()["sha256"]
    assert len(invoke.sent) == 1 + int(replay)
    if replay:
        assert invoke.sent[-1] == ("consultar_envio_documento", {"upload_id": _ID})


@pytest.mark.parametrize("change", [{"sha256": "0" * 64}, {"file_size": 99}, {"file_size": 13.0}])
def test_ged_rejects_any_present_mismatch_without_further_calls(invoke, tmp_path, change):
    for state in [_complete(), _replay()]:
        _upload(invoke, tmp_path, {**state, **change}, code=1)
    assert [name for name, _ in invoke.sent] == ["preparar_envio_documento"] * 2


@pytest.mark.parametrize(
    "change",
    [
        {"status": "ready"},
        {"document_id": _ID},
        {"upload_id": _DOCUMENT},
        {"file_size": 8},
        {"sha256": "b" * 64},
    ],
)
def test_replay_requires_progress_of_same_document_and_original(invoke, tmp_path, change):
    invoke.responses["consultar_envio_documento"] = [{**_complete(), **change}]
    _upload(invoke, tmp_path, _replay(), code=1)
    assert len(invoke.sent) == 2


def test_missing_hash_after_purge_never_invents_proof_or_loops(invoke, tmp_path):
    progress = _complete()
    progress.pop("sha256")
    invoke.responses["consultar_envio_documento"] = [progress]
    _upload(invoke, tmp_path, _replay(), code=1)
    assert len(invoke.sent) == 2


def test_bad_completion_during_part_transfer_stops_batch(invoke, tmp_path):
    data = b"A" * (files._PART + 1)
    state = {
        **_complete(data),
        "status": "receiving",
        "part_size": files._PART,
        "total_parts": 2,
        "missing_parts": [2],
    }
    state.pop("document_id")
    invoke.responses["enviar_parte_documento"] = [{**_complete(data), "sha256": "c" * 64}]
    report = _upload(invoke, tmp_path, state, code=1, data=data)
    assert report["active_upload"]["missing_parts"] == [2]
    assert invoke.sent[-1][1]["part_number"] == 2


@pytest.mark.parametrize("broken", [{"batches": None}, {"client_keys": []}])
def test_invalid_prior_client_receipt_requires_review_without_overriding_explicit_key(
    invoke, broken
):
    operation = "v1.clients.create"
    prior = {"office_id": _ID, "operation_id": operation, **broken}
    (batches.receipt_directory() / "inconsistente.json").write_text(json.dumps(prior))
    cmd = ["lote", "enviar", operation, "-", "--confirmar", "--justificativa", _REASON]
    record = {"body": {"name": "Exemplo local"}}
    invoke(*cmd, data=record, code=2)
    assert not invoke.sent
    invoke(*cmd, data={**record, "idempotency_key": "confirmada-123"})
    assert invoke.sent[0][1]["items"][0]["idempotency_key"] == "confirmada-123"


@pytest.mark.parametrize("field", ["upload_id", "document_id"])
def test_ged_invalid_ids_require_review_before_repeating(invoke, tmp_path, field):
    _upload(invoke, tmp_path, {**_complete(), field: "inválido"}, code=1)
    assert len(invoke.sent) == 1


@pytest.mark.parametrize("operation", ["v1.clients.create", "v1.clients.update"])
@pytest.mark.parametrize("first_inline", [True, False])
@pytest.mark.parametrize("retry_inline", [True, False])
def test_phone_reason_cannot_hide_previous_write(invoke, operation, first_inline, retry_inline):
    cmd = ["lote", "enviar", operation, "-", "--confirmar"]
    path = {"client_id": _ID} if operation.endswith(".update") else {}

    def submit(inline, reason, code=0):
        body = {"name": "Pessoa de teste", "phone": "0" * 11}
        opts = []
        if inline:
            body["identity_review_reason"] = reason
        else:
            opts = ["--justificativa", reason]
        return invoke(*cmd, *opts, data={"body": body, "path_parameters": path}, code=code)

    submit(first_inline, _REASON)
    submit(retry_inline, _REASON)
    assert (
        invoke.sent[0][1]["items"][0]["idempotency_key"]
        == invoke.sent[1][1]["items"][0]["idempotency_key"]
    )
    denied = submit(retry_inline, _CHANGED, code=2)
    assert "idempotency_key" in denied.stderr and len(invoke.sent) == 2


@pytest.mark.parametrize("external", [True, False])
@pytest.mark.parametrize("bad_receipt", [True, False])
def test_uncertain_client_write_is_reserved_before_dispatch(
    invoke, tmp_path, external, bad_receipt
):
    from cli_anything.firmaos.core.mcp import Failure

    cmd = [
        "lote",
        "enviar",
        "v1.clients.create",
        "-",
        "--confirmar",
        "--tamanho",
        "1",
        "--justificativa",
    ]
    data = [{"body": {"name": f"Exemplo {i}"}} for i in range(3)]
    path = tmp_path / "receipt.json"
    options = ["--recibo", str(path)] if external else []
    mcp = invoke.call
    keys = []

    def lost(tool, args):
        if tool == "processa_submit_batch":
            keys.append(args["items"][0]["idempotency_key"])
            if len(keys) == 2:
                # Verify the index really exists *before* any response, including
                # the private copy when the user specified a custom receipt.
                files = list(batches.receipt_directory().glob("*.json"))
                assert len(files) == 1
                snapshot = json.loads(files[0].read_text())
                assert list(snapshot["client_keys"].values()) == keys
                assert snapshot["unconfirmed_client_keys"] == [keys[-1]]
                if bad_receipt:
                    return {"operation_id": args["operation_id"], "items": []}
                raise Failure("Resposta perdida", 5)
        return mcp(tool, args)

    invoke.call = lost
    interrupted = invoke(*cmd, _REASON, *options, data=data, code=5)
    report = json.loads(interrupted.stdout)
    assert report["interrupted"] and report["needs_review"] and report["next_item"] == 2
    assert report["unconfirmed_client_keys"] == [keys[-1]]
    assert len(report["client_keys"]) == 2
    assert _REASON not in interrupted.stdout and "Exemplo" not in interrupted.stdout
    assert json.loads(Path(report["receipt_file"]).read_text()) == report
    invoke(*cmd, _CHANGED, data=data[1], code=2)
    assert len(keys) == 2
    retry = json.loads(invoke(*cmd, _REASON, data=data).stdout)
    assert keys[0:2] == keys[2:4]
    assert "unconfirmed_client_keys" not in retry and "needs_review" not in retry
    assert len(retry["client_keys"]) == 3


def test_invalid_phone_request_releases_local_key(invoke):
    cmd = ["lote", "enviar", "v1.clients.create", "-", "--confirmar", "--justificativa"]
    record = {"body": {"name": "Exemplo"}}
    mcp = invoke.call

    def rejected(tool, args):
        result = mcp(tool, args)
        if tool == "processa_submit_batch":
            result["items"][0]["status"] = "invalid"
        return result

    invoke.call = rejected
    result = json.loads(invoke(*cmd, _REASON, data=record, code=1).stdout)
    assert result["client_keys"] == {} and "unconfirmed_client_keys" not in result
    invoke.call = mcp
    invoke(*cmd, _CHANGED, data=record)
    assert len(invoke.sent) == 2


def test_two_different_automatic_reasons_same_client_are_not_two_registrations(invoke):
    data = [{"body": {"name": "Exemplo", "identity_review_reason": r}} for r in [_REASON, _CHANGED]]
    cmd = ["lote", "enviar", "v1.clients.create", "-", "--confirmar", "--tamanho", "1"]
    invoke(*cmd, data=data, code=2)
    assert not invoke.sent


@pytest.mark.parametrize("part", [True, False])
def test_ged_reconciliation_failure_keeps_verified_ids_and_original_code(invoke, tmp_path, part):
    from cli_anything.firmaos.core.mcp import Failure

    data = b"B" * (files._PART + 1) if part else _DATA
    path = tmp_path / "teste.pdf"
    path.write_bytes(data)
    receipt = tmp_path / "attempt.json"
    called = []
    mcp = invoke.call

    def replay(tool, args):
        if tool == "consultar_escritorio_atual":
            return mcp(tool, args)
        called.append(tool)
        if tool == "consultar_envio_documento":
            current = json.loads(receipt.read_text())
            assert current["needs_review"] and current["active_upload"]["upload_id"] == _ID
            raise Failure("Consulta interrompida.", 5)
        if part and tool == "preparar_envio_documento":
            return {
                **_complete(data),
                "status": "receiving",
                "missing_parts": [2],
                "total_parts": 2,
                "part_size": files._PART,
            }
        return _replay()

    invoke.call = replay
    result = invoke("ged", "enviar", str(path), "--recibo", str(receipt), "--confirmar", code=5)
    report = json.loads(result.stdout)
    assert json.loads(receipt.read_text()) == report
    assert report["interrupted"] and report["needs_review"] and not report["uploads"]
    assert report["active_upload"]["status"] == "reconciling"
    assert report["active_upload"]["document_id"] == _DOCUMENT
    assert report["active_upload"]["upload_id"] == _ID
    assert f"ged consultar {_ID}" in result.stderr and "Repita a entrada" not in result.stderr
    assert called == [
        "preparar_envio_documento",
        *(["enviar_parte_documento"] if part else []),
        "consultar_envio_documento",
    ]

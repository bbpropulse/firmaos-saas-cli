"""CLI contracts for batched commands, approval boundaries and imports."""

import json
from pathlib import Path
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from file_permissions import create_link, is_private

from cli_anything.firmaos import batches


@pytest.fixture
def run():
    @click.group()
    def cli():
        pass

    batches.register(cli)

    class MockClient:
        def __init__(self):
            self.office = str(uuid4())
            self.actor = str(uuid4())
            self.connection = str(uuid4())
            self.calls = []
            self.next_result = None

        def call(self, tool, payload):
            if tool == "consultar_escritorio_atual":
                return {"escritorio_id": self.office, "conexao_migracao_id": self.connection}
            self.calls.append((tool, payload))
            if self.next_result:
                return self.next_result(tool, payload)
            if tool == "processa_submit_batch":
                return {
                    "operation_id": payload["operation_id"],
                    "items": [
                        {
                            "index": index,
                            "idempotency_key": row["idempotency_key"],
                            "status": "completed",
                        }
                        for index, row in enumerate(payload["items"])
                    ],
                    "approval_batches": [],
                }
            if tool == "importar_movimentacoes_historicas":
                return _direct_receipt(payload)
            return {"ok": True}

        def __call__(self, args, data=None, *, code=0, dry=False):
            obj = {
                "client": lambda: self,
                "emit": lambda value: click.echo(json.dumps(value)),
                "json": True,
                "dry_run": dry,
            }
            result = CliRunner().invoke(
                cli, args, input=data if isinstance(data, str) else json.dumps(data), obj=obj
            )
            assert result.exit_code == code, (result.output, result.exception)
            self.stdout = result.stdout
            return json.loads(result.output) if not code else result.output

    return MockClient()


def test_submit_splits_by_count_and_retains_stable_keys(run):
    lines = "\n".join(json.dumps({"body": {"title": f"Tarefa {n}"}}) for n in range(203))
    command = ["lote", "enviar", "v1.tasks.create", "-", "--confirmar"]
    result = run(command, lines)
    assert result["counts"] == {"completed": 203}
    assert [len(page["items"]) for _, page in run.calls] == [100, 100, 3]
    run(command, lines)
    assert run.calls[:3] == run.calls[3:]


def test_previews_do_not_confirm_and_shared_phone_is_forwarded(run):
    reason = "O telefone da família pertence a pessoas distintas."
    run(
        ["lote", "enviar", "v1.clients.create", "-", "--preparar", "--justificativa", reason],
        [{"body": {"name": "Pessoa"}}],
    )
    assert run.calls[0][1]["identity_review_reason"] == reason
    assert run.calls[0][1]["prepare"] is True and run.calls[0][1]["confirm"] is False


def test_local_preview_never_contacts_server_and_counts_utf8_bytes(run):
    result = run(
        ["lote", "enviar", "v1.tasks.create", "-"],
        [{"body": {"a": "á" * 150000 + i}} for i in "xy"],
        dry=True,
    )
    assert result["batch_sizes"] == [1, 1]
    assert not run.calls


@pytest.mark.parametrize(
    "invalid",
    [
        '[{"body": {"value": NaN}}]',
        '{"body":{},"body":{}}',
        '{"name":"x"}',
        "[]",
        [{"body": {}}] * 2,
        [{"body": {}, "idempotency_key": "short"}],
        [{"body": {"name": "first"}}, {"body": {"name": "x" * 525000}}],
    ],
)
def test_validate_entire_file_before_any_submission(run, invalid):
    run(["lote", "enviar", "v1.clients.create", "-", "--confirmar"], invalid, code=2)
    assert not run.calls


def test_rejects_repeated_process_even_across_batch_boundaries(run):
    identifier = str(uuid4())
    rows = [
        {"body": {"assignee": n}, "path_parameters": {"process_id": pid}}
        for n, pid in enumerate((identifier, identifier.upper()))
    ]
    run(
        ["lote", "enviar", "v1.processes.assign", "-", "--tamanho", "1", "--confirmar"],
        rows,
        code=2,
    )
    assert not run.calls


def test_requires_confirmation_before_calling_remote(run):
    run(["lote", "enviar", "v1.tasks.create", "-"], {"body": {}}, code=2)
    run(["historico", "importar", "-", "--origem", "legado"], {}, code=2)
    run(["lote", "retomar", "-"], {}, code=2)
    assert not run.calls


def test_partial_batch_failure_emits_receipts_and_nonzero_exit(run):
    def response(tool, args):
        return {
            "operation_id": args["operation_id"],
            "items": [
                {
                    "idempotency_key": args["items"][0]["idempotency_key"],
                    "index": 0,
                    "status": "conflict",
                }
            ],
        }

    run.next_result = response
    output = run(["lote", "enviar", "v1.tasks.create", "-", "--confirmar"], {"body": {}}, code=1)
    assert json.loads(output)["counts"] == {"conflict": 1}


def _page(tool, args):
    assert tool == "processa_review_approval_batch"
    ids = args["approval_ids"]
    offset = args["offset"]
    selected = sorted(ids)[offset : offset + args["limit"]]
    cursor = offset + len(selected)
    return {
        "manifest_digest": "a" * 64,
        "total": len(ids),
        "offset": offset,
        "next_offset": cursor if cursor < len(ids) else None,
        "items": [{"id": item} for item in selected],
        "execution_available": True,
        "chat_approval_phrase": "FRASE HUMANA",
        "chat_rejection_phrase": "RECUSA HUMANA",
    }


def _approval_result(tool, args):
    ids = sorted(args["approval_ids"])
    result = {
        "approval_ids": ids,
        "count": len(ids),
        "status": "approved" if args.get("approve", True) else "rejected",
        "manifest_digest": args["reviewed_manifest_digest"],
    }
    if args.get("execute_reviewed", True):
        result["execucao"] = {
            "total": len(ids),
            "concluidos": len(ids),
            "recibos": [
                {"approval_id": i, "status": "completed", "operation_id": "v1.processes.update"}
                for i in ids
            ],
        }
    return result


def test_review_requires_group_when_receipt_contains_multiple_groups(run):
    ids = [str(uuid4()) for _ in range(45)]
    receipt = {"approval_batches": [{"approval_ids": ids[:1]}, {"approval_ids": ids}]}
    run(["lote", "revisar", "-"], receipt, code=2)
    assert not run.calls
    run.next_result = _page
    review = run(["lote", "revisar", "-", "--grupo", "2"], receipt)
    assert [args["offset"] for _, args in run.calls] == [0, 20, 40]
    assert review["approval_ids"] == ids and len(review["pages"]) == 3
    run.next_result = _approval_result
    action = ["lote", "decidir", "-", "--aprovar", "--executar"]
    run(action, review, code=2)
    run([*action, "--frase", "ERRADA"], review, code=2)
    run([*action, "--frase", "FRASE HUMANA"], {**review, "pages": review["pages"][:-1]}, code=1)
    assert len(run.calls) == 3
    assert run([*action, "--frase", "FRASE HUMANA"], review)["execucao"]["concluidos"] == len(ids)
    assert run.calls[-1] == (
        "processa_decide_approval_batch_chat",
        {
            "approval_ids": ids,
            "approve": True,
            "reviewed_manifest_digest": "a" * 64,
            "execute_reviewed": True,
            "user_confirmation": "FRASE HUMANA",
        },
    )
    run(["lote", "retomar", "-", "--confirmar"], review)
    assert run.calls[-1] == (
        "processa_resume_approval_batch",
        {"approval_ids": ids, "reviewed_manifest_digest": "a" * 64},
    )


def test_manifest_change_or_incomplete_pagination_is_refused(run):
    def mismatch(tool, args):
        page = _page(tool, args)
        if args["offset"]:
            page["manifest_digest"] = "b" * 64
        return page

    run.next_result = mismatch
    run(["lote", "revisar", "-"], [str(uuid4()) for _ in range(24)], code=1)
    assert all(tool == "processa_review_approval_batch" for tool, _ in run.calls)


def test_decision_from_stdin_never_auto_approves_and_respects_channel(run, tmp_path):
    identifier = str(uuid4())
    review = {
        "id": identifier,
        "status": "pending",
        "payload_digest": "3" * 64,
        "chat_rejection_phrase": "RECUSAR EXPERIMENTO",
    }
    path = tmp_path / "revisao.json"
    path.write_text(json.dumps(review))
    run(["aprovacao", "decidir", str(path), "--aprovar", "--frase", "-"], "APROVAR", code=1)
    assert not run.calls
    run(["aprovacao", "decidir", str(path), "--recusar", "--frase", "-"], "RECUSAR EXPERIMENTO\n")
    assert run.calls[-1] == (
        "processa_decide_approval_chat",
        {
            "approval_id": identifier,
            "approve": False,
            "reviewed_payload_digest": "3" * 64,
            "user_confirmation": "RECUSAR EXPERIMENTO",
        },
    )


def _direct_receipt(payload):
    size = len(payload["rows"])
    return {
        "total_rows": size,
        "inserted": size,
        "already_present": 0,
        "publication_count": sum(row["kind"] == "publication" for row in payload["rows"]),
        "migration_id": str(uuid4()),
    }


def _progress(run, mid, cursor=0, batches=1, size=1):
    return {
        "office_id": run.office,
        "actor_id": run.actor,
        "migration_id": mid,
        "status": "active" if cursor < batches else "completed",
        "root_sha256": "a" * 64,
        "source_system": "legado",
        "next_sha256": (
            ("a" * 64 if not cursor else f"{cursor:064x}") if cursor < batches else None
        ),
        "total_batches": batches,
        "next_batch": cursor,
        "total_rows": batches * size,
        "processed_rows": cursor * size,
        "publication_count": 0,
        "processed_publications": 0,
        "ged_count": 0,
        "ged_sha256": None,
        "executor_connection_id": None,
    }


def test_direct_jsonl_splits_and_deduplicates_history(run):
    args = ["historico", "importar", "-", "--origem", "arquivo", "--confirmar"]
    entries = [
        {
            "external_id": str(n),
            "kind": "movement",
            "process_id": str(uuid4()),
            "event_date": "2026-12-01T08:30:00-03:00",
            "title": "Sentença",
        }
        for n in range(501)
    ]
    run(args, entries + [entries[0]], code=2)
    assert run(args, entries, dry=True)["batch_sizes"] == [500, 1]
    assert not run.calls
    run(args, entries)
    assert [len(data["rows"]) for _, data in run.calls] == [500, 1]
    assert all(tool == "importar_movimentacoes_historicas" for tool, _ in run.calls)


def test_manifest_activation_and_resume_use_server_checkpoint(run):
    mid = str(uuid4())
    run(["historico", "preparar", mid, "--confirmar"])
    run(["historico", "ativar", mid, "--confirmar", "--aprovacao", str(uuid4())])
    assert run.calls[0][1]["idempotency_key"] == run.calls[1][1]["idempotency_key"]
    assert run.calls[0][1]["prepare"] and not run.calls[1][1]["prepare"]

    def receipt(tool, args):
        cursor = len(run.calls) - 1
        return {
            **_progress(run, mid, cursor, 4),
            "inserted": 1,
            "already_present": 0,
        }

    run.next_result = receipt
    result = run(["historico", "executar", mid, "--ate-concluir", "--confirmar"])
    assert run.calls[2] == ("consultar_migracao_historica", {"migration_id": mid})
    assert [data["idempotency_key"].rsplit(".", 1)[-1] for _, data in run.calls[3:]] == ["2", "3"]
    assert result["status"] == "completed"


def _history_record(index):
    return {
        "kind": "movement",
        "external_id": str(index),
        "title": "Sentença",
        "event_date": "2026-12-01T08:30:00-03:00",
        "process_id": str(uuid4()),
    }


@pytest.mark.parametrize("history", [False, True])
def test_partial_communication_failure_leaves_private_batch_receipt(run, tmp_path, history):
    receipt = tmp_path / "parcial.json"
    if history:
        command = ["historico", "importar", "-", "--origem", "legado"]
        size = 500
        rows = [_history_record(n) for n in range(size + 1)]
    else:
        command = ["lote", "enviar", "v1.tasks.create", "-"]
        size = 100
        rows = [{"body": {"title": f"privado-{n}"}} for n in range(size + 1)]
    command += ["--confirmar", "--recibo", str(receipt)]
    group = {"approval_ids": [str(uuid4()) for _ in range(size)]}

    def response(tool, args):
        if len(run.calls) == 2:
            saved = json.loads(receipt.read_text())
            assert saved["next_item"] == size + 1
            raise click.ClickException("Falha de comunicação")
        if history:
            return _direct_receipt(args)
        return {
            "operation_id": args["operation_id"],
            "items": [
                {
                    "index": i,
                    "idempotency_key": row["idempotency_key"],
                    "status": "pending",
                    "approval_id": group["approval_ids"][i],
                }
                for i, row in enumerate(args["items"])
            ],
            "approval_batches": [group],
        }

    run.next_result = response
    run(command, rows, code=1)
    report = json.loads(receipt.read_text())
    assert json.loads(run.stdout) == report
    assert report["office_id"] == run.office
    assert report["interrupted"] and report["next_batch"] == 2 and report["next_item"] == size + 1
    assert len(report["batches"]) == 1
    if history:
        assert report["batches"][0]["idempotency_key"] == run.calls[0][1]["idempotency_key"]
    else:
        assert report["approval_batches"] == [group]
    assert "privado-" not in receipt.read_text()
    assert is_private(receipt)
    run(command, rows, code=2)
    assert json.loads(receipt.read_text()) == report and len(run.calls) == 2
    run.next_result = None
    run(command[:-2], rows)
    assert run.calls[:2] == run.calls[2:]


@pytest.mark.parametrize(
    "bad",
    [
        {"event_date": "2026-01-01"},
        {"event_date": "2026-01-01T02:04"},
        {"event_date": "2026-02-30T10:15Z"},
        {"event_date": "2026-02-20T10:15+01:99"},
        {"process_id": "not-id"},
        {"event_type": "decisionx"},
        {"description": 2},
        {"title": "a" * 256},
        {"source_author": ""},
        {"external_id": "a" * 161},
        {"unexpected": True},
        {"kind": "publication", "description": "  "},
        {"kind": "publication", "description": "texto", "title": "a" * 250},
    ],
)
def test_history_checks_late_rows_in_dry_run_and_real_commands(run, bad):
    rows = [_history_record(n) for n in range(501)]
    rows[-1].update(bad)
    for dry in [True, False]:
        output = run(
            ["historico", "importar", "-", "--origem", "legado", "--confirmar"],
            rows,
            dry=dry,
            code=2,
        )
        assert "501" in output
    assert not run.calls


@pytest.mark.parametrize("interrupt", [False, True])
def test_history_counts_this_execution_separately_from_server_checkpoint(run, interrupt):
    mid = str(uuid4())

    def response(tool, payload):
        i = len(run.calls) - 1
        if i == 2 and interrupt:
            raise click.ClickException("Conexão perdida")
        return {
            **_progress(run, mid, 4 + i, 6, 10),
            "inserted": [0, 7, 9][i],
            "already_present": [0, 3, 1][i],
        }

    run.next_result = response
    run(["historico", "executar", mid, "--ate-concluir", "--confirmar"], code=int(interrupt))
    result = json.loads(run.stdout)
    assert result["interrupted"] is interrupt
    assert result["start_batch"] == 4 and result["next_batch"] == (5 if interrupt else 6)
    assert result["processed_rows"] == (50 if interrupt else 60)
    assert result["inserted"] == (7 if interrupt else 16)
    assert result["already_present"] == (3 if interrupt else 4)
    assert result["last_call"] == (
        {"inserted": 7, "already_present": 3}
        if interrupt
        else {"inserted": 9, "already_present": 1}
    )
    assert json.loads(Path(result["receipt_file"]).read_text()) == result


def test_history_link_private_output(run, tmp_path):
    target = tmp_path / "link.json"
    plan = {
        "upload_url": f"https://app.firmaos.com.br/mcp/historico#office={run.office}&request=fmos_private_secret",
        "office_id": run.office,
        "migration_id": str(uuid4()),
        "source_system": "teste",
    }
    run.next_result = lambda *_: plan
    cmd = ["historico", "link", "teste", "--saida", str(target)]
    run(cmd, dry=True)
    run(cmd[:3], dry=True)
    assert "historico enviar --origem" in run(cmd[:3], code=2)
    broken = tmp_path / "symlink"
    create_link(broken, tmp_path / "missing")
    for name in ["-", str(tmp_path / "missing" / "link"), str(broken)]:
        run([*cmd[:-1], name], code=2)
    assert not target.exists() and not run.calls
    result = run(cmd)
    assert result["migration_id"] == plan["migration_id"] and "secret" not in run.stdout
    assert json.loads(target.read_text()) == plan
    assert is_private(target)
    run(cmd, code=2)
    assert len(run.calls) == 1
    invalid = tmp_path / "invalid.json"
    run.next_result = lambda *_: {**plan, "upload_url": "https://wrong.invalid/#secret"}
    assert "secret" not in run([*cmd[:-1], str(invalid)], code=2)
    assert not invalid.exists()


def test_history_execution_reuses_cursor_after_lost_response(run):
    mid = str(uuid4())
    cmd = ["historico", "executar", mid, "--ate-concluir", "--confirmar"]

    # The first command advanced one block. The next block failed before the
    # server committed anything, so the same idempotency key must be retried.
    def response(tool, payload):
        number = len(run.calls)
        if number == 3:
            raise click.ClickException("Não foi possível executar o bloco.")
        cursor = {1: 0, 2: 1, 4: 1, 5: 2}[number]
        return {
            **_progress(run, mid, cursor, 2, 5),
            "inserted": 5,
            "already_present": 0,
        }

    run.next_result = response
    run(cmd, code=1)
    first = json.loads(run.stdout)
    assert first["interrupted"] and first["batches"][0]["idempotency_key"] == f"history.{mid}.run.0"
    result = run(cmd)
    assert run.calls[2] == run.calls[4]
    assert result["batches"][0]["idempotency_key"] == f"history.{mid}.run.1"
    assert result["inserted"] == 5 and result["processed_rows"] == 10
    assert json.loads(Path(first["receipt_file"]).read_text()) == first


def test_history_refuses_wrong_office_before_executing_manifest(run):
    mid = str(uuid4())
    run.next_result = lambda *_: {
        **_progress(run, mid, 0, 2),
        "office_id": str(uuid4()),
    }
    run(["historico", "executar", mid, "--confirmar"], code=1)
    assert [tool for tool, _ in run.calls] == ["consultar_migracao_historica"]


@pytest.mark.parametrize("operation", ["v1.nao.existe", "v1.tasks.list", "v1.tasks.update"])
def test_batch_preview_rejects_unknown_or_incomplete_route(run, operation):
    run(["lote", "enviar", operation, "-"], [{"body": {"title": "Teste"}}], dry=True, code=2)
    assert not run.calls


@pytest.mark.parametrize("dry", [True, False])
def test_batch_destination_before_contact(run, dry, tmp_path):
    path = tmp_path / "prior.json"
    path.write_text("anterior")
    run(
        ["lote", "enviar", "v1.tasks.create", "-", "--confirmar", "--recibo", str(path)],
        [{"body": {"title": "Teste"}}],
        dry=dry,
        code=2,
    )
    assert not run.calls and path.read_text() == "anterior"


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("mode", ["--preparar", "--confirmar"])
@pytest.mark.parametrize("bad_path", [{}, {"task_id": str(uuid4()), "other": str(uuid4())}])
def test_validate_routes_before_first_group(run, dry, mode, bad_path):
    rows = [
        {"body": {"title": "Revisar"}, "path_parameters": {"task_id": str(uuid4())}}
        for _ in range(101)
    ]
    rows[-1]["path_parameters"] = bad_path
    result = run(["lote", "enviar", "v1.tasks.update", "-", mode], rows, code=2, dry=dry)
    assert "item 101" in result and not run.calls


@pytest.mark.parametrize("mismatch", [None, "alias", "path", "batch", "item"])
def test_new_alias_uses_authorized_batch_contract(run, mismatch):
    operation = "v1.new.update"
    run.tools = lambda: {"processa_describe_capability": {}}
    contract = {
        "alias": "v1.other.update" if mismatch == "alias" else operation,
        "path": None if mismatch == "path" else "/new/{item_id}",
        "envio_em_lote": {} if mismatch == "batch" else {"ferramenta": "processa_submit_batch"},
    }

    def describe(tool, args):
        assert tool == "processa_describe_capability" and args == {"operation_id": operation}
        run.next_result = None
        return contract

    run.next_result = describe
    row = {"body": {}, "path_parameters": {} if mismatch == "item" else {"item_id": str(uuid4())}}
    run(["lote", "enviar", operation, "-", "--confirmar"], row, code=2 if mismatch else 0)
    assert [tool for tool, _ in run.calls] == ["processa_describe_capability"] + (
        [] if mismatch else ["processa_submit_batch"]
    )


def _manifest(progress):
    return {
        "file_sha256": "e" * 64,
        "plan": {
            **{
                k: progress[k]
                for k in (
                    "migration_id",
                    "office_id",
                    "source_system",
                    "root_sha256",
                    "total_batches",
                    "total_rows",
                    "publication_count",
                    "ged_sha256",
                    "ged_count",
                    "executor_connection_id",
                )
            },
            "movement_count": progress["total_rows"] - progress["publication_count"],
        },
    }


@pytest.fixture
def refused(run):
    from cli_anything.firmaos.core.mcp import Failure

    mid = str(uuid4())
    command = ["historico", "executar", mid, "--confirmar"]
    initial = _progress(run, mid, 0, 2)

    def failure(tool, args):
        if tool == "consultar_migracao_historica":
            return initial
        assert tool == "executar_migracao_por_arquivo"
        raise Failure("FirmaOS API returned HTTP 422: Validação recusada.", 4)

    run.next_result = failure
    assert "--nova-tentativa" in run(command, code=4)
    prior = json.loads(run.stdout)
    assert prior["interrupted"] and prior["next_batch"] == 0 and not prior["batches"]
    assert prior["attempt"] == {
        "number": 0,
        "http_status": 422,
        "outcome": "refused",
        "idempotency_key": f"history.{mid}.run.0",
    }
    return [*command, "--nova-tentativa", prior["receipt_file"]], initial


def test_explicit_retry_reconciles_manifest_and_keeps_key_after_transport_loss(run, refused):
    from cli_anything.firmaos.core.mcp import Failure

    cmd, initial = refused
    mid = initial["migration_id"]
    seen = []

    def reply(tool, args):
        if tool == "consultar_manifesto_migracao_historica":
            return _manifest(initial)
        if tool == "consultar_migracao_historica":
            return initial
        assert tool == "executar_migracao_por_arquivo"
        seen.append(args["idempotency_key"])
        if len(seen) == 1:
            raise Failure("Conexão perdida.", 5)
        return {**_progress(run, mid, len(seen) - 1, 2), "inserted": 1, "already_present": 0}

    run.next_result = reply
    run(cmd, dry=True)
    assert len(run.calls) == 2
    run(cmd, code=5)
    interrupted = json.loads(run.stdout)
    assert interrupted["attempt"]["outcome"] == "unconfirmed"
    assert interrupted["needs_review"] and interrupted["attempt"]["idempotency_key"] == seen[0]
    run([*cmd[:-1], interrupted["receipt_file"]], code=2)
    result = run([*cmd, "--ate-concluir"])
    assert seen == [f"history.{mid}.run.0.retry.1"] * 2 + [f"history.{mid}.run.1"]
    assert [b["idempotency_key"] for b in result["batches"]] == seen[1:]
    assert result["status"] == "completed" and result["inserted"] == 2


@pytest.mark.parametrize(
    "mismatch",
    [
        "actor_id",
        "office_id",
        "connection",
        "oauth",
        "migration_id",
        "executor_connection_id",
        "cursor",
        "source_system",
        "root_sha256",
        "file_sha256",
        "movement_count",
        "total_rows",
        "expired",
    ],
)
def test_explicit_retry_never_writes_if_scope_manifest_or_progress_changed(run, refused, mismatch):
    cmd, initial = refused
    manifest = _manifest(initial)
    current = initial.copy()
    if mismatch == "connection":
        run.office = str(uuid4())
    elif mismatch == "oauth":
        run.connection = str(uuid4())
    elif mismatch == "cursor":
        current = _progress(run, initial["migration_id"], 1, 2)
    elif mismatch == "expired":
        current["status"] = "expired"
    elif mismatch == "file_sha256":
        del manifest["file_sha256"]
    elif mismatch in ("actor_id", "office_id", "executor_connection_id", "migration_id"):
        current[mismatch] = str(uuid4())
    else:
        manifest["plan"][mismatch] = 1
    run.next_result = lambda tool, _: {
        "consultar_migracao_historica": current,
        "consultar_manifesto_migracao_historica": manifest,
    }[tool]
    run(cmd, code=1)
    assert not any(tool == "executar_migracao_por_arquivo" for tool, _ in run.calls[2:])


@pytest.mark.parametrize(
    "code, message",
    [
        (4, "FirmaOS API returned HTTP 409: Consulte o resultado antes de repetir a operação."),
        (4, "FirmaOS API returned HTTP 429: Aguarde."),
        (4, "FirmaOS API returned HTTP 503: Serviço indisponível."),
        (4, "FirmaOS API timed out"),
        (5, "Perda de resposta."),
    ],
)
def test_unknown_outcome_blocks_key_rotation(run, code, message):
    from cli_anything.firmaos.core.mcp import Failure

    mid = str(uuid4())
    cmd = ["historico", "executar", mid, "--confirmar"]

    def response(tool, payload):
        if tool == "consultar_migracao_historica":
            return _progress(run, mid)
        raise Failure(message, code)

    run.next_result = response
    run(cmd, code=code)
    failed = json.loads(run.stdout)
    assert failed["attempt"]["outcome"] == "unconfirmed" and failed["needs_review"]
    run([*cmd, "--nova-tentativa", failed["receipt_file"]], code=2)
    assert len(run.calls) == 2
    run(cmd, code=code)
    assert run.calls[1] == run.calls[3]


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"inserted": 5},
        {"inserted": True},
        {"already_present": -1},
        {"total_rows": 0},
        {"publication_count": 1},
        {"status": "failed"},
        {"reconciled": True},
        {"replayed": True, "inserted": None},
    ],
)
def test_bad_direct_receipt_never_advances_local_cursor(run, bad):
    def response(tool, args):
        return {**_direct_receipt(args), **bad} if bad else {}

    run.next_result = response
    run(
        ["historico", "importar", "-", "--origem", "legado", "--confirmar"],
        [_history_record(1)],
        code=1,
    )
    failed = json.loads(run.stdout)
    assert failed["interrupted"] and failed["next_item"] == failed["next_batch"] == 1
    assert not failed["batches"]


def test_reconciled_direct_receipt_preserves_meaning_of_counts(run):
    def response(tool, args):
        return {
            **_direct_receipt(args),
            "replayed": True,
            "reconciled": True,
            "inserted": 0,
            "already_present": 1,
            "status": "completed",
        }

    run.next_result = response
    result = run(
        ["historico", "importar", "-", "--origem", "legado", "--confirmar"], [_history_record(1)]
    )
    batch = result["batches"][0]
    assert batch["replayed"] and batch["reconciled"] and batch["inserted"] == 0
    assert result["next_item"] is None and not result["interrupted"]


@pytest.mark.parametrize(
    "bad",
    [
        {"inserted": 5},
        {"inserted": True},
        {"already_present": -1},
        {"already_present": None},
        {"total_rows": 5},
        {"processed_rows": 2},
        {"processed_rows": 0},
        {"status": "active"},
        {"next_batch": 0},
        {"publication_count": 2},
        {"processed_publications": 1},
        {"office_id": str(uuid4())},
        {"actor_id": str(uuid4())},
        {"root_sha256": "e" * 64},
        {"source_system": "outro"},
        {"next_sha256": "b" * 64},
        {"total_batches": True},
        {"continue_with": "executar_migracao_por_arquivo"},
        {"replayed": True, "inserted": None},
    ],
)
def test_execution_rejects_invalid_delta_or_checkpoint(run, bad):
    mid = str(uuid4())

    def response(tool, args):
        if tool == "consultar_migracao_historica":
            return _progress(run, mid)
        return {**_progress(run, mid, 1), "inserted": 1, "already_present": 0, **bad}

    run.next_result = response
    run(["historico", "executar", mid, "--confirmar", "--ate-concluir"], code=1)
    failed = json.loads(run.stdout)
    assert failed["status"] == "active" and failed["interrupted"] and failed["needs_review"]
    assert not failed["batches"] and failed["processed_rows"] == failed["next_batch"] == 0
    assert len(run.calls) == 2


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_jsonl_preserves_literal_and_escaped_unicode_separators(run, separator, eol):
    records = [{**_history_record(n), "description": f"Início{separator}Fim"} for n in range(2)]
    cmd = ["historico", "importar", "-", "--origem", "antigo", "--confirmar"]
    for ascii_only in (False, True):
        raw = eol.join(json.dumps(row, ensure_ascii=ascii_only) for row in records)
        run(cmd, raw)
    assert run.calls[0] == run.calls[1]
    assert run.calls[0][1]["rows"] == records


def test_jsonl_syntax_error_identifies_physical_line_without_leaking_content(run):
    raw = '{"body":{}}\n\n{"body":{"title":"sigilo"\n'
    output = run(["lote", "enviar", "v1.tasks.create", "-", "--confirmar"], raw, code=2)
    assert "linha 3" in output and "sigilo" not in output and not run.calls


def test_receipt_tampering_with_refused_key_is_rejected_before_network(run, refused):
    cmd, _ = refused
    previous = json.loads(Path(cmd[-1]).read_text())
    previous["attempt"]["idempotency_key"] += ".retry.8"
    run([*cmd[:-1], "-"], previous, code=2)
    assert len(run.calls) == 2


def test_approver_cannot_execute_for_delegated_connection(run):
    mid = str(uuid4())
    run.next_result = lambda *_: {**_progress(run, mid), "executor_connection_id": str(uuid4())}
    run(["historico", "executar", mid, "--confirmar"], code=1)
    assert [name for name, _ in run.calls] == ["consultar_migracao_historica"]


def test_refusal_never_rotates_key_without_explicit_request(run, refused):
    command, _ = refused
    run(command[:-2], code=4)
    assert run.calls[1] == run.calls[3]


def test_replayed_progress_without_counters_demands_review(run):
    mid = str(uuid4())

    def response(tool, args):
        if tool == "consultar_migracao_historica":
            return _progress(run, mid, 0, 2)
        return {**_progress(run, mid, 1, 2), "replayed": True, "result_ids": {"migration_id": mid}}

    run.next_result = response
    output = run(["historico", "executar", mid, "--confirmar", "--ate-concluir"], code=1)
    assert "sem contadores" in output
    report = json.loads(run.stdout)
    assert report["needs_review"] and report["interrupted"]
    assert report["next_batch"] == 0 and len(run.calls) == 2


@pytest.mark.parametrize("split", ["count", "max", "bytes"])
@pytest.mark.parametrize("after", [{"opposing_party_id": None}, {"additional_parties": []}])
def test_opposing_party_conflicts_before_any_page(run, split, after):
    ids = [str(uuid4()) for _ in range(100 if split == "max" else 1)]
    cmd = ["lote", "enviar", "v1.processes.update", "-", "--preparar"]
    if split == "count":
        cmd.extend(["--tamanho", "1"])
    fixed = {"expected_updated_at": "2026-02-02T12:00:00Z"}
    if split == "bytes":
        fixed["notes"] = "x" * 270000
    rows = [
        {"body": {**fixed, "opposing_party_id": str(uuid4())}, "path_parameters": {"process_id": i}}
        for i in ids
    ]
    rows.append({"body": {**fixed, **after}, "path_parameters": {"process_id": ids[0].upper()}})
    for dry in [True, False]:
        message = run(cmd, rows, code=2, dry=dry)
        assert f"Item {len(rows)}" in message
    assert not run.calls


def test_multiple_distinct_stages_on_same_process_are_not_duplicates(run):
    cmd = [
        "lote",
        "enviar",
        "v1.processes.create_journey_stage",
        "-",
        "--preparar",
        "--tamanho",
        "1",
    ]
    process = str(uuid4())
    rows = [
        {
            "body": {"tribunal": "TJ", "degree": degree, "request_id": str(uuid4())},
            "path_parameters": {"process_id": process},
        }
        for degree in ["1º grau", "2º grau"]
    ]
    assert run(cmd, rows, dry=True)["batch_sizes"] == [1, 1]
    rows[1]["body"]["request_id"] = rows[0]["body"]["request_id"].upper()
    run(cmd, rows, code=2)
    assert not run.calls


def test_relation_pair_is_the_same_in_reverse(run):
    a, b = str(uuid4()), str(uuid4())
    rows = [
        {
            "path_parameters": {"process_id": source},
            "body": {
                "target_process_id": target,
                "relation": "recurso",
                "request_id": str(uuid4()),
            },
        }
        for source, target in ((a, b), (b, a))
    ]
    run(
        [
            "lote",
            "enviar",
            "v1.processes.create_journey_relation",
            "-",
            "--preparar",
            "--tamanho",
            "1",
        ],
        rows,
        code=2,
    )
    assert not run.calls


@pytest.mark.parametrize("command", ["resume", "decide"])
@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.pop("execucao"),
        lambda r: r.update(count=1),
        lambda r: r.update(approval_ids=[r["approval_ids"][0]] * 2),
        lambda r: r.update(approval_ids=[r["approval_ids"][0], None]),
        lambda r: r.update(manifest_digest="b" * 64),
        lambda r: r.update(status="rejected"),
        lambda r: r["execucao"].update(concluidos=1, total=1, recibos=r["execucao"]["recibos"][:1]),
        lambda r: r["execucao"].update(concluidos=1),
        lambda r: r["execucao"].update(concluidos=True),
        lambda r: r["execucao"]["recibos"][0].update(status="needs_review"),
        lambda r: r["execucao"]["recibos"][0].update(status="unknown"),
        lambda r: r["execucao"]["recibos"][0].update(approval_id=str(uuid4())),
        lambda r: r["execucao"]["recibos"][0].update(approval_id=r["approval_ids"][1]),
        lambda r: r["execucao"]["recibos"].pop(),
    ],
)
def test_decision_execution_requires_complete_consistent_receipts(run, change, command):
    ids = [str(uuid4()), str(uuid4())]
    run.next_result = _page
    review = run(["lote", "revisar", "-"], ids)

    def reply(tool, args):
        data = _approval_result(tool, args)
        change(data)
        return data

    run.next_result = reply
    args = (
        ["lote", "retomar", "-", "--confirmar"]
        if command == "resume"
        else ["lote", "decidir", "-", "--aprovar", "--executar", "--frase", "FRASE HUMANA"]
    )
    assert "diverge" in run(args, review, code=5)
    assert len(run.calls) == 2


def test_partial_batch_preserves_receipts_for_recovery_and_decision_only_works(run):
    ids = [str(uuid4()), str(uuid4())]
    run.next_result = _page
    review = run(["lote", "revisar", "-"], ids)

    def reply(tool, args):
        result = _approval_result(tool, args)
        result["execucao"]["recibos"][1].update(status="needs_review")
        result["execucao"]["concluidos"] = 1
        return result

    run.next_result = reply
    cmd = ["lote", "retomar", "-", "--confirmar"]
    assert run(cmd, review, dry=True)["dry_run"] is True
    run(cmd, review, code=1)
    assert json.loads(run.stdout)["execucao"]["concluidos"] == 1
    run.next_result = _approval_result
    for flag, phrase, expected in [
        ("--aprovar", "FRASE HUMANA", "approved"),
        ("--recusar", "RECUSA HUMANA", "rejected"),
    ]:
        result = run(["lote", "decidir", "-", flag, "--frase", phrase], review)
        assert result["status"] == expected and "execucao" not in result

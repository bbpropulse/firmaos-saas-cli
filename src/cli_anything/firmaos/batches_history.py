"""History transfer by direct JSONL or an approved, server-side manifest."""

from __future__ import annotations

from pathlib import Path

import click

from .batch_receipts import journal, receipt_option
from .batch_validation import validate_history_row
from .batches import (
    _INPUT,
    chunks,
    client,
    digest,
    dry_run,
    emit,
    encoded,
    object_result,
    read_input,
    require_confirmation,
    rows,
)
from .batches_history_receipts import (
    DIRECT,
    EXECUTE,
    MANIFEST,
    attempt_key,
    checkpoint,
    execution_key,
    reconcile,
    refusal_status,
    refused_attempt,
    resume_direct,
    validate_direct,
    validate_execution,
)
from .terminal.hosted_mcp_access import private_output

_AUTHORIZE = "autorizar_migracao_historica"
_PROGRESS = "consultar_migracao_historica"


@click.group()
def historico():
    """Importe por grupos ou acompanhe um manifesto de arquivo autorizado."""


@historico.command("importar")
@click.argument("entrada", type=_INPUT)
@click.option("--origem", required=True, help="Nome estável do sistema de origem.")
@click.option("--confirmar", is_flag=True)
@click.option(
    "--nova-tentativa",
    type=_INPUT,
    metavar="RECIBO",
    help="Após corrigir uma recusa definitiva, use o recibo da recusa e a entrada original. "
    "Se perdeu a resposta, repita o mesmo comando e mantenha o recibo de origem.",
)
@receipt_option
def direct(entrada, origem, confirmar, nova_tentativa, recibo):
    """Importação direta, sem aprovação intermediária. Aceita JSON, JSONL ou -.

    Cada registro exige kind, external_id, process_id, event_date e title.
    Arquivos extensos podem usar o fluxo de manifesto com historico link.
    """
    require_confirmation(confirmar)
    if "\x00" in origem or not 1 <= len(origem.strip()) <= 100:
        raise click.UsageError("A origem deve ter de 1 a 100 caracteres.")
    records = rows(entrada)
    seen = set()
    for number, row in enumerate(records, 1):
        clean = validate_history_row(row, number, direct=True)
        key = clean["kind"], clean["external_id"]
        if key in seen:
            raise click.UsageError(f"Registro de origem repetido no item {number}.")
        seen.add(key)
    fixed = {"source_system": origem.strip(), "confirm": True}
    pages = list(chunks(records, fixed, "rows", 500, 8 * 1024 * 1024))
    report = {
        "tool": DIRECT,
        "rows": len(records),
        "input_digest": digest([fixed, records]),
        "batches": [],
        "next_batch": 1,
        "next_item": 1,
    }
    # Keep the original 1.2.0 keys for every ordinary submission and replay.
    keys = ["history." + digest({**fixed, "rows": page}) for page in pages]
    attempt = 0
    if nova_tentativa:
        attempt = resume_direct(report, read_input(nova_tentativa), pages, keys)
    start = report["next_batch"]
    if dry_run():
        emit(
            {
                "dry_run": True,
                "tool": DIRECT,
                "start_batch": start,
                "batch_sizes": [len(page) for page in pages[start - 1 :]],
            }
        )
        return
    mcp = client()
    connection = "required" if attempt else "optional"
    with journal(mcp, report, recibo, migration_connection=connection) as save:
        for i in range(start, len(pages) + 1):
            page = pages[i - 1]
            key = attempt_key(keys[i - 1], attempt)
            report["attempt"] = {
                "number": attempt,
                "idempotency_key": key,
                "outcome": "unconfirmed",
            }
            save()
            try:
                result = object_result(
                    mcp.call(DIRECT, {**fixed, "rows": page, "idempotency_key": key})
                )
                validate_direct(result, page)
            except click.ClickException as exc:
                if status := refusal_status(exc, direct=True):
                    report["attempt"].update(outcome="refused", http_status=status)
                    guidance = (
                        "Após corrigir a causa, use --nova-tentativa com o recibo desta recusa."
                        if "connection_id" in report
                        else "Conexão sem identificador. Confira o resultado antes de retomar."
                    )
                else:
                    report["needs_review"] = True
                    guidance = "Confira o resultado e preserve a mesma chave ao repetir o comando original."
                exc.message = f"Interrupção no grupo {i}. {guidance} " + exc.format_message()
                raise
            report["batches"].append({**result, "idempotency_key": key, "attempt_number": attempt})
            report.pop("attempt")
            report["next_batch"] = i + 1 if i < len(pages) else None
            report["next_item"] = report["next_item"] + len(page) if i < len(pages) else None
            save()
            attempt = 0
    emit(report)


@historico.command("link")
@click.argument("origem")
@click.option(
    "--saida",
    type=click.Path(path_type=Path, dir_okay=False),
    help="Arquivo JSON privado novo. Obrigatório fora da simulação.",
)
def upload_link(origem, saida):
    """Grave o link privado para uso com historico enviar --link-arquivo.

    Para solicitar o link e enviar o JSONL diretamente, use historico enviar --origem.
    """
    from .history_upload import _link

    if "\x00" in origem or not 1 <= len(origem.strip()) <= 100:
        raise click.UsageError("A origem deve ter de 1 a 100 caracteres.")
    if saida is not None and (
        saida == Path("-") or saida.exists() or saida.is_symlink() or not saida.parent.is_dir()
    ):
        raise click.UsageError("Escolha um arquivo novo em uma pasta existente para --saida.")
    args = {"source_system": origem.strip()}
    if dry_run():
        emit(client().call("preparar_envio_historico", args))
        return
    if saida is None:
        raise click.UsageError(
            "Use --saida ARQUIVO para guardar o link privado ou historico enviar --origem para enviar diretamente."
        )
    try:
        # Reserve the private destination before obtaining a ticket. An error
        # discards the incomplete file and never prints the server response.
        with private_output(saida) as stream:
            result = object_result(client().call("preparar_envio_historico", args))
            _, _, migration, _ = _link(result, source=args["source_system"])
            stream.write(encoded(result))
    except FileExistsError as exc:
        raise click.UsageError("A saída já existe. Escolha um arquivo novo.") from exc
    except OSError as exc:
        raise click.ClickException("Não foi possível gravar o link privado.") from exc
    emit({"file": str(saida), "migration_id": migration})


@historico.command("manifesto")
@click.argument("migracao", type=click.UUID)
def manifest(migracao):
    """Confira o resumo e os totais calculados pelo servidor."""
    emit(client().call(MANIFEST, {"migration_id": str(migracao)}))


@historico.command("progresso")
@click.argument("migracao", type=click.UUID)
def progress(migracao):
    """Consulte a posição do plano ativado e o estado da execução."""
    emit(client().call(_PROGRESS, {"migration_id": str(migracao)}))


def _authorization(identifier):
    return {"migration_id": str(identifier), "idempotency_key": f"history.{identifier}.authorize"}


@historico.command("preparar")
@click.argument("migracao", type=click.UUID)
@click.option("--confirmar", is_flag=True)
def prepare(migracao, confirmar):
    """Prepare o pedido de aprovação do manifesto já conferido."""
    require_confirmation(confirmar)
    emit(client().call(_AUTHORIZE, {**_authorization(migracao), "prepare": True}))


@historico.command("ativar")
@click.argument("migracao", type=click.UUID)
@click.option("--aprovacao", type=click.UUID, required=True)
@click.option("--confirmar", is_flag=True)
def activate(migracao, aprovacao, confirmar):
    """Ative o arquivo após a aprovação individual do manifesto."""
    require_confirmation(confirmar)
    emit(
        client().call(
            _AUTHORIZE,
            {
                **_authorization(migracao),
                "approval_id": str(aprovacao),
                "prepare": False,
                "confirm": True,
            },
        )
    )


@historico.command("executar")
@click.argument("migracao", type=click.UUID)
@click.option("--confirmar", is_flag=True)
@click.option(
    "--ate-concluir", is_flag=True, help="Repita somente enquanto o servidor avançar no manifesto."
)
@click.option(
    "--nova-tentativa",
    type=_INPUT,
    metavar="RECIBO",
    help="Após corrigir uma recusa definitiva, confira o plano e tente outra chave. "
    "Se a resposta se perder, repita o comando com o mesmo recibo de origem.",
)
@receipt_option
def execute(migracao, confirmar, ate_concluir, nova_tentativa, recibo):
    """Processe o arquivo já aprovado. Repita o comando para retomar do servidor."""
    require_confirmation(confirmar)
    identifier = str(migracao)
    args = {"migration_id": identifier}
    attempt = 0
    if nova_tentativa:
        previous, attempt = refused_attempt(read_input(nova_tentativa), identifier)
    if dry_run():
        tools = ([MANIFEST] if attempt else []) + [_PROGRESS, EXECUTE]
        emit({"dry_run": True, "tools": tools, **args})
        return
    mcp = client()
    if attempt:
        manifest = object_result(mcp.call(MANIFEST, args))
    state = checkpoint(mcp.call(_PROGRESS, args), identifier)
    if attempt:
        reconcile(previous, state, manifest)
    report = {
        **state,
        "tool": EXECUTE,
        "start_batch": state["next_batch"],
        "inserted": 0,
        "already_present": 0,
        "last_call": None,
        "batches": [],
    }
    if attempt:
        report["connection_id"] = previous["connection_id"]
    with journal(mcp, report, recibo, migration_connection="required") as save:
        while state["status"] == "active":
            key = execution_key(state, attempt)
            # Keep the key even when interrupted between submitting and receiving a receipt.
            report["attempt"] = {
                "number": attempt,
                "idempotency_key": key,
                "outcome": "unconfirmed",
            }
            save()
            try:
                reply = object_result(
                    mcp.call(EXECUTE, {**args, "confirm": True, "idempotency_key": key})
                )
                progress, deltas = validate_execution(reply, state)
            except click.ClickException as exc:
                if status := refusal_status(exc):
                    report["attempt"].update(outcome="refused", http_status=status)
                    exc.message += (
                        " Após corrigir a causa, use --nova-tentativa com o recibo desta recusa."
                    )
                else:
                    report["needs_review"] = True
                    exc.message += " Confira o progresso e mantenha a mesma chave ao repetir."
                raise
            for field, delta in deltas.items():
                report[field] += delta
            report["batches"].append(
                {
                    "idempotency_key": key,
                    "start_batch": state["next_batch"],
                    "next_batch": progress["next_batch"],
                    **deltas,
                    **{k: reply[k] for k in ("replayed", "reconciled") if k in reply},
                }
            )
            report.pop("attempt")
            state = progress
            report.update(state, last_call=deltas, continue_with=reply.get("continue_with"))
            save()
            if not ate_concluir:
                break
            attempt = 0
    emit(report)

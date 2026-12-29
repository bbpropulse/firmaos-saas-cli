"""Reconcile history receipts before changing a checkpoint or retrying a refused call."""

from __future__ import annotations

import re
from uuid import UUID

import click

from .core.mcp import Failure

DIRECT = "importar_movimentacoes_historicas"
EXECUTE = "executar_migracao_por_arquivo"
MANIFEST = "consultar_manifesto_migracao_historica"
_PLAN = (
    "migration_id",
    "office_id",
    "root_sha256",
    "source_system",
    "total_rows",
    "total_batches",
    "publication_count",
    "ged_count",
    "ged_sha256",
    "executor_connection_id",
)
_SCOPE = (*_PLAN, "actor_id")
_POSITION = ("next_batch", "next_sha256", "processed_rows", "processed_publications")
_COUNTERS = ("inserted", "already_present")
_REFUSALS = {400, 403, 404, 409, 410, 413, 422}


def _counts(data, *fields):
    return all(type(data.get(k)) is int and data[k] >= 0 for k in fields)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _fits(batches, rows, publications):
    return batches <= rows <= batches * 500 and 0 <= publications <= rows


def checkpoint(data, migration):
    """Only retain server checkpoint fields, never a server-supplied local journal."""
    if (
        not isinstance(data, dict)
        or data.get("migration_id") != migration
        or not _uuid(data.get("office_id"))
        or not _uuid(data.get("actor_id"))
        or (
            data.get("executor_connection_id") is not None
            and not _uuid(data["executor_connection_id"])
        )
        or not isinstance(data.get("source_system"), str)
        or not 1 <= len(data["source_system"].strip()) <= 100
        or not _sha(data.get("root_sha256"))
        or not _counts(
            data,
            "next_batch",
            "total_batches",
            "processed_rows",
            "total_rows",
            "processed_publications",
            "publication_count",
            "ged_count",
        )
        or data["ged_count"] > 10_000
        or (
            not _sha(data.get("ged_sha256"))
            if data["ged_count"]
            else data.get("ged_sha256") is not None
        )
    ):
        raise click.ClickException("O progresso não corresponde à migração solicitada.")
    cursor, total = data["next_batch"], data["total_batches"]
    done, publications = data["processed_rows"], data["processed_publications"]
    if (
        not cursor <= total <= 50_000
        or data["total_rows"] > 1_000_000
        or not _fits(cursor, done, publications)
        or not _fits(
            total - cursor, data["total_rows"] - done, data["publication_count"] - publications
        )
        or data.get("status") != ("completed" if cursor == total else "active")
        or "next_sha256" not in data
        or (data["next_sha256"] is not None if cursor == total else not _sha(data["next_sha256"]))
        or (not cursor and total and data["next_sha256"] != data["root_sha256"])
    ):
        raise click.ClickException("Progresso inválido ou plano inativo. Confira a migração.")
    return {k: data.get(k) for k in (*_SCOPE, *_POSITION, "status", "expires_at")}


def refusal_status(exc, *, direct=False):
    # Only a tool refusal from the backend is conclusive. Transport errors, timeouts,
    # rate limits and a generic 409 (possibly an in-flight reservation) are ambiguous.
    if not isinstance(exc, Failure) or exc.exit_code != 4:
        return None
    match = re.search(r"\bAPI returned HTTP (4[0-9]{2}): (.*)", exc.format_message())
    if not match:
        return None
    status = int(match[1])
    if status == 409 and direct:
        # Direct import rolls this conflict back. A generic conflict may be in flight.
        return status if match[2].strip() == "Registro histórico de origem divergente." else None
    if status == 409 and not match[2].startswith(
        (
            "Plano ou registro de origem divergente.",
            "Seu acesso mudou durante a operação.",
            "O conteúdo ou a sequência do lote não corresponde ao plano aprovado.",
            "O lote não corresponde às quantidades aprovadas.",
        )
    ):
        return None
    return status if status in _REFUSALS else None


def attempt_key(base, number):
    return f"{base}.retry.{number}" if number else base


def execution_key(state, attempt):
    return attempt_key(f"history.{state['migration_id']}.run.{state['next_batch']}", attempt)


def _next_attempt(receipt, base):
    attempt = receipt.get("attempt")
    if (
        receipt.get("interrupted") is not True
        or receipt.get("needs_review", False) is not False
        or not _uuid(receipt.get("connection_id"))
        or not isinstance(attempt, dict)
        or attempt.get("outcome") != "refused"
        or not _counts(attempt, "number", "http_status")
        or attempt["http_status"] not in _REFUSALS
        or len(attempt_key(base, attempt["number"] + 1)) > 128
        or attempt.get("idempotency_key") != attempt_key(base, attempt["number"])
    ):
        raise click.UsageError(
            "Use --nova-tentativa apenas com o recibo de uma recusa definitiva. "
            "Se perdeu a resposta, repita o comando original."
        )
    return attempt["number"] + 1


def resume_direct(report, receipt, pages, keys):
    """Keep the verified prefix and retry only the rejected group with a new key."""
    invalid = "O recibo não corresponde à entrada, à origem ou aos grupos já concluídos."
    if (
        not isinstance(receipt, dict)
        or receipt.get("tool") != DIRECT
        or not _uuid(receipt.get("office_id"))
        or not _counts(receipt, "rows", "next_batch", "next_item")
        or receipt["rows"] != report["rows"]
        or receipt.get("input_digest") != report["input_digest"]
        or not isinstance(receipt.get("batches"), list)
    ):
        raise click.UsageError(invalid)
    completed = receipt["batches"]
    cursor = len(completed)
    if (
        cursor >= len(pages)
        or receipt["next_batch"] != cursor + 1
        or receipt["next_item"] != 1 + sum(map(len, pages[:cursor]))
    ):
        raise click.UsageError(invalid)
    attempt = _next_attempt(receipt, keys[cursor])
    for i, batch in enumerate(completed):
        if (
            not isinstance(batch, dict)
            or not _counts(batch, "attempt_number")
            or batch.get("idempotency_key") != attempt_key(keys[i], batch["attempt_number"])
        ):
            raise click.UsageError(invalid)
        try:
            validate_direct(batch, pages[i])
        except click.ClickException:
            raise click.UsageError(invalid) from None
    report.update(
        office_id=receipt["office_id"],
        connection_id=receipt["connection_id"],
        next_batch=receipt["next_batch"],
        next_item=receipt["next_item"],
        batches=completed,
    )
    return attempt


def refused_attempt(receipt, migration):
    """Repeated use of the same receipt must always derive the same retry key."""
    try:
        previous = checkpoint(receipt, migration)
    except click.ClickException:
        raise click.UsageError("O recibo de recusa não corresponde à migração.") from None
    if receipt.get("tool") != EXECUTE or previous["status"] != "active":
        raise click.UsageError("O recibo de recusa não corresponde à migração.")
    attempt = _next_attempt(receipt, execution_key(previous, 0))
    return {**previous, "connection_id": receipt["connection_id"]}, attempt


def reconcile(previous, current, manifest):
    plan = manifest.get("plan")
    if (
        not isinstance(plan, dict)
        or not _sha(manifest.get("file_sha256"))
        or not _counts(
            plan, "total_rows", "total_batches", "movement_count", "publication_count", "ged_count"
        )
        or plan["movement_count"] + plan["publication_count"] != plan["total_rows"]
        or any(plan.get(k) != current[k] for k in _PLAN)
        or any(current[k] != previous[k] for k in (*_SCOPE, *_POSITION, "status"))
    ):
        raise click.ClickException(
            "O manifesto, a conta ou a posição mudou. Confira historico progresso antes de retomar."
        )


def _deltas(data, rows):
    replayed = data.get("replayed", False)
    reconciled = data.get("reconciled", False)
    if replayed is True and not _counts(data, *_COUNTERS):
        raise click.ClickException(
            "Repetição sem contadores confirmados. Confira o progresso antes de retomar."
        )
    if (
        type(replayed) is not bool
        or type(reconciled) is not bool
        or not _counts(data, *_COUNTERS)
        or data["inserted"] + data["already_present"] != rows
        or (reconciled and (not replayed or data["inserted"] != 0))
    ):
        raise click.ClickException("O servidor devolveu contadores de histórico inválidos.")
    return {k: data[k] for k in _COUNTERS}


def validate_direct(data, page):
    _deltas(data, len(page))
    if (
        not _counts(data, "total_rows", "publication_count")
        or data["total_rows"] != len(page)
        or data["publication_count"] != sum(r["kind"] == "publication" for r in page)
        or data.get("status", "completed") != "completed"
        or ("migration_id" in data and not _uuid(data["migration_id"]))
    ):
        raise click.ClickException("O recibo não confere com o grupo de histórico enviado.")


def validate_execution(data, previous):
    progress = checkpoint(data, previous["migration_id"])
    batches = progress["next_batch"] - previous["next_batch"]
    rows = progress["processed_rows"] - previous["processed_rows"]
    publications = progress["processed_publications"] - previous["processed_publications"]
    if (
        any(progress[k] != previous[k] for k in _SCOPE)
        or batches <= 0
        or progress["next_sha256"] == previous["next_sha256"]
        or not _fits(batches, rows, publications)
        or (
            "continue_with" in data
            and data["continue_with"] != (EXECUTE if progress["status"] == "active" else None)
        )
    ):
        raise click.ClickException("Avanço incompatível com o manifesto. Confira o progresso.")
    return progress, _deltas(data, rows)

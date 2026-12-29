"""Shared rules for direct processa_submit_batch and managed batches."""

from collections import Counter

import click

from .mcp import Failure

_FAILURES = {
    "invalid",
    "error",
    "conflict",
    "rejected",
    "expired",
    "failed",
    "needs_review",
    "processing",
}


def normalize_reason(operation, reason):
    if reason is None:
        return None
    if (
        operation not in {"v1.clients.create", "v1.clients.update"}
        or not isinstance(reason, str)
        or not 10 <= len(reason.strip()) <= 2000
    ):
        raise click.UsageError(
            "A justificativa de telefone exige 10 a 2000 caracteres e um lote de pessoas."
        )
    return reason.strip()


def check_batch_result(result, operation, items):
    """Bind each returned status to its source row, even without a counts summary."""
    invalid = (
        "Recibo do lote inconsistente. Confira os registros antes de repetir. "
        "Mantenha as chaves originais."
    )
    received = result.get("items") if isinstance(result, dict) else None
    if (
        not isinstance(received, list)
        or result.get("operation_id") != operation
        or len(received) != len(items)
        or not isinstance(result.get("approval_batches", []), list)
    ):
        raise Failure(invalid, 5)
    counts = Counter()
    for index, (row, item) in enumerate(zip(received, items, strict=True)):
        if (
            not isinstance(row, dict)
            or type(row.get("index")) is not int
            or row["index"] != index
            or row.get("idempotency_key") != item["idempotency_key"]
            or not isinstance(row.get("status"), str)
            or not row["status"].strip()
        ):
            raise Failure(invalid, 5)
        counts[row["status"]] += 1
    if "counts" in result:
        reported = result["counts"]
        if (
            not isinstance(reported, dict)
            or any(type(count) is not int for count in reported.values())
            or reported != dict(counts)
        ):
            raise Failure(invalid, 5)
    return counts


def raise_for_batch_errors(counts):
    # Always emit the receipt first, including partial results and pending approvals.
    if any(counts.get(status) for status in _FAILURES):
        raise click.exceptions.Exit(1)

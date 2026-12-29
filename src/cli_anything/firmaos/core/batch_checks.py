"""Shared rules for direct processa_submit_batch and managed batches."""

from collections import Counter
from uuid import UUID

import click

from .contracts import valid_key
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


_STATUSES = _FAILURES | {"completed", "pending", "approved", "consumed", "ready", "receiving"}
_INVALID_GROUP = (
    "Aprovações incompatíveis com os itens do lote. Consulte o estado das solicitações "
    "e obtenha uma nova revisão antes de decidir."
)


def _approval_id(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise Failure(_INVALID_GROUP, 5) from None
    return value


def check_groups(result, operation):
    """Verify each grouped proposal exactly once, including interleaved review types."""
    grouped = {}
    pending = set()
    for row in result["items"]:
        if row.get("operation_id", operation) != operation:
            raise Failure(_INVALID_GROUP, 5)
        if row["status"] != "pending":
            continue
        identifier = _approval_id(row.get("approval_id"))
        if identifier in pending:
            raise Failure(_INVALID_GROUP, 5)
        pending.add(identifier)
        # Identity-token reviews require an individual consultation, never a group.
        if row.get("review_tool") == "processa_get_approval":
            if operation not in {"v1.clients.create", "v1.clients.update"}:
                raise Failure(_INVALID_GROUP, 5)
        else:
            grouped[identifier] = row

    groups = result.get("approval_batches", [])
    for group in groups:
        if not isinstance(group, dict) or group.get("operation_id", operation) != operation:
            raise Failure(_INVALID_GROUP, 5)
        ids = group.get("approval_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
            raise Failure(_INVALID_GROUP, 5)
        previous = -1
        for identifier in ids:
            item = grouped.pop(_approval_id(identifier), None)
            if (
                item is None
                or item["index"] <= previous
                or group.get("required_review", item.get("required_review"))
                != item.get("required_review")
            ):
                raise Failure(_INVALID_GROUP, 5)
            previous = item["index"]
    if (
        grouped
        or "approval_ids" in result
        and (len(groups) != 1 or groups[0]["approval_ids"] != result["approval_ids"])
    ):
        raise Failure(_INVALID_GROUP, 5)
    return pending


def check_saved_groups(report):
    """A managed receipt may be copied between machines. Recheck links before using it."""
    operation = report.get("operation_id")
    if not isinstance(operation, str) or not operation:
        raise Failure(_INVALID_GROUP, 5)
    pages = report.get("batches", [report])
    if not isinstance(pages, list) or not pages:
        raise Failure(_INVALID_GROUP, 5)
    groups = []
    seen = set()
    keys = set()
    for page in pages:
        items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(items, list) or not items or any(not isinstance(i, dict) for i in items):
            raise Failure(_INVALID_GROUP, 5)
        for item in items:
            key = item.get("idempotency_key")
            if not valid_key(key) or key in keys:
                raise Failure(_INVALID_GROUP, 5)
            keys.add(key)
        check_batch_result(page, operation, items, seen=seen)
        groups.extend(page.get("approval_batches", []))
    if groups != report.get("approval_batches"):
        raise Failure(_INVALID_GROUP, 5)
    return operation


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


def check_batch_result(result, operation, items, *, seen=None):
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
            or row["status"] not in _STATUSES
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
    approvals = check_groups(result, operation)
    if seen is not None:
        if seen & approvals:
            raise Failure(_INVALID_GROUP, 5)
        seen.update(approvals)
    return counts


def raise_for_batch_errors(counts):
    # Always emit the receipt first, including partial results and pending approvals.
    if any(counts.get(status) for status in _FAILURES):
        raise click.exceptions.Exit(1)

"""Apply office batch conflicts across all pages before any request."""

from uuid import UUID

import click

# Mirror hosted_registration_review.CHAT_ONLY_APPROVALS and import_keys.
_REQUESTS = {
    "v1.documents.complete_mcp_upload",
    "v1.documents.prepare_hosted_upload",
    "v1.calendar.create_event",
    "v1.deadlines.create_hosted_deadline",
    "v1.judicial_sessions.configure_hosted_session",
    "v1.finance.create_expense",
    "v1.finance.record_expense_payment",
    "v1.processes.create_journey_stage",
    "v1.processes.create_journey_relation",
}
_TARGETS = {
    "v1.processes.assign": "process_id",
    "v1.documents.complete_mcp_upload": "upload_id",
    "v1.finance.record_expense_payment": "expense_id",
    "v1.judicial_sessions.configure_hosted_session": "event_id",
}


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        # Shape and format validation are separate. Never echo the original value.
        return None


def check_batch_conflict(operation, paths, body, seen, position):
    """Share seen across the entire input, including count and byte boundaries."""
    parties = operation == "v1.processes.update" and (
        "opposing_party_id" in body or "additional_parties" in body
    )
    keys = set()
    if (operation in _REQUESTS or parties) and (request := _uuid(body.get("request_id"))):
        keys.add(("request_id", request))
    target = "process_id" if parties else _TARGETS.get(operation)
    if target and (identifier := _uuid(paths.get(target))):
        keys.add((target, identifier))
    if operation == "v1.processes.create_journey_relation":
        origin = _uuid(paths.get("process_id"))
        other = _uuid(body.get("target_process_id"))
        if origin and other:
            keys.add(("pair", *sorted((origin, other))))
    elif operation == "v1.finance.create_expense":
        payment = body.get("historical_payment")
        if isinstance(payment, dict) and payment.get("source_id"):
            keys.add(("payment", str(payment["source_id"]).strip()))
    if keys & seen:
        raise click.UsageError(
            f"Item {position} com pedido, processo, vínculo, arquivo ou pagamento repetido. "
            "Confira a entrada completa antes de enviar o lote."
        )
    seen.update(keys)

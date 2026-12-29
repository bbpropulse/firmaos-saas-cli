"""Fixed SaaS rules missing from generated schemas. Never infer a server-side revision."""

import re
from copy import deepcopy
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from uuid import UUID
from zoneinfo import ZoneInfo

import click

# policy.required_state_fields and required_present_state_fields for hosted MCP.
# The first administrative snapshot is explicitly null. Omitting it is different.
_REVISIONS = {
    "POST /api/v1/office/tasks/{task_id}/complete": "concluir_tarefa",
    "POST /api/v1/office/tasks/{task_id}/review": "revisar_tarefa",
    "PUT /api/v1/office/calendar/events/{event_id}": "editar_compromisso",
    "PUT /api/v1/office/processes/{process_id}/administrative-profile": "atualizar_dossie_administrativo",
    "POST /api/v1/office/tasks/delegation/apply": "aplicar_distribuicao_de_tarefas",
}
_DELEGATION = "aplicar_distribuicao_de_tarefas"
_ADMIN = "atualizar_dossie_administrativo"


def _require_revision(schema, name):
    field = "preview_digest" if name == _DELEGATION else "expected_updated_at"
    schema["required"] = sorted({*schema.get("required", ()), field})
    if name != _ADMIN:
        properties = schema.setdefault("properties", {})
        # Preserve the supplied format and any stricter contract. Never replace
        # the definition shared with the delegation preview or native sessions.
        prop = properties.setdefault(field, {})
        if "anyOf" in prop:
            variants = [part for part in prop["anyOf"] if part.get("type") != "null"]
            if len(variants) == 1:
                prop.pop("anyOf")
                prop.update(variants[0])
        prop["type"] = "string"
        if prop.get("default") is None:
            prop.pop("default", None)


def project_tool_revision(name, schema):
    if name not in _REVISIONS.values():
        return schema
    root = deepcopy(schema)
    data = root.get("properties", {}).get("lote" if name == _DELEGATION else "dados")
    if isinstance(data, dict):
        if "$ref" in data:
            data = root.get("$defs", {}).get(data["$ref"].split("/")[-1])
        if isinstance(data, dict):
            _require_revision(data, name)
    return root


def project_revisions(catalog):
    """Project the five operation-specific guards into api descrever and validation."""
    projected = catalog.setdefault("mcp_operations", {})
    for route, name in _REVISIONS.items():
        operation = deepcopy(projected.get(route, catalog["operations"][route]))
        request = operation["requestBody"]
        request["required"] = True
        media = request["content"]["application/json"]
        schema = media["schema"]
        if "anyOf" in schema:
            # TaskCompleteRequest is nullable in the shared API declaration.
            (schema,) = [s for s in schema["anyOf"] if s.get("type") != "null"]
        if "$ref" in schema:
            schema = deepcopy(catalog["schemas"][schema["$ref"].split("/")[-1]])
        _require_revision(schema, name)
        media["schema"] = schema
        projected[route] = operation
    return catalog


# The hosted service has a single office calendar. Use the same IANA rules on
# all platforms, including Windows, regardless of the terminal's local time.
_OFFICE_ZONE = ZoneInfo("America/Recife")


def office_today() -> date:
    return datetime.now(_OFFICE_ZONE).date()


def check_event_period(body):
    """Compare supplied instants. Partial edits may still need the server row."""
    if not isinstance(body, dict):
        return
    instants = []
    for field in ("start_at", "end_at"):
        value = body.get(field)
        if value is None:
            continue
        try:
            instant = datetime.fromisoformat(value.upper())
            if instant.tzinfo is None:
                raise ValueError
            local = instant.astimezone(_OFFICE_ZONE)
        except (TypeError, ValueError, AttributeError, OverflowError):
            raise click.UsageError("Informe as datas do compromisso com fuso horário.") from None
        if body.get("all_day") is True and local.time() != time.min:
            raise click.UsageError(
                "Para dia inteiro, use a meia-noite do escritório (America/Recife) no início e no fim."
            )
        instants.append(instant)
    if len(instants) == 2 and instants[1] <= instants[0]:
        raise click.UsageError(
            "O fim do compromisso deve ser posterior ao início. Confira os fusos."
        )


def _check_payment_date(payment):
    if not isinstance(payment, dict) or payment.get("payment_date") is None:
        return
    try:
        paid = date.fromisoformat(payment["payment_date"])
    except (TypeError, ValueError):
        raise click.UsageError("Informe payment_date no formato AAAA-MM-DD.") from None
    if paid > office_today():
        raise click.UsageError("A data da baixa não pode ser futura. Agende o lançamento.")


def _check_expense_patch(body):
    changes = body.keys() - {"expected_updated_at", "duplicate_confirmation"}
    if not changes:
        raise click.UsageError("Informe pelo menos um campo da despesa para alterar.")
    for key in ("description", "amount", "category"):
        if key in changes and (body[key] is None or not str(body[key]).strip()):
            raise click.UsageError(f"Preencha {key} para alterar a despesa.")


def check_expense(body):
    if not isinstance(body, dict) or "amount" not in body:
        return
    try:
        amount = Decimal(str(body["amount"]))
        if (
            amount.is_finite()
            and 0 < amount < 10**13
            and amount == amount.quantize(Decimal("0.01"))
        ):
            return
    except (ValueError, InvalidOperation):
        pass
    raise click.UsageError("Informe amount positivo com até 13 dígitos inteiros e 2 decimais.")


_JUDICIAL = {"court", "tribunal", "client_role", "opposing_party_id", "additional_parties"}
_ADMINISTRATIVE = {
    "protocol_number",
    "authority_scope",
    "authority_name",
    "administrative_kind",
    "administrative_phase",
    "official_portal_url",
    "next_review_at",
}
_TERMINAL = ("archived", "concluded", "cancelled")


def _check_cnj(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9.\-\s]+", value):
        digits = re.sub(r"[^0-9]", "", value)
        if len(digits) == 20 and int(digits[7:9]) == 98 - int(digits[:7] + digits[9:] + "00") % 97:
            return
    raise click.UsageError("Informe process_number com o número CNJ válido do processo judicial.")


def _check_process_fields(body, *, creating):
    if "type" in body and (not isinstance(body["type"], str) or not body["type"].strip()):
        raise click.UsageError("Informe o tipo do processo.")
    if bool(body.get("external_source")) != bool(body.get("external_id")) or (
        not creating and ("external_source" in body) != ("external_id" in body)
    ):
        raise click.UsageError("Informe external_source e external_id juntos.")
    if body.get("status") == "suspended":
        raise click.UsageError("A suspensão de processo exige o fluxo próprio.")
    if body.get("end_date") is not None:
        if (creating or "status" in body) and body.get("status") not in _TERMINAL:
            raise click.UsageError(
                "A data de encerramento exige processo concluído, arquivado ou cancelado."
            )
        try:
            end = date.fromisoformat(body["end_date"])
            if body.get("start_date") and end < date.fromisoformat(body["start_date"]):
                raise click.UsageError("O encerramento não pode ser anterior ao início.")
        except (ValueError, TypeError):
            raise click.UsageError(
                "Confira as datas de início e encerramento do processo."
            ) from None
        # Hosted office_today defaults to Recife (UTC-03), independent of the
        # operator's timezone. The server checks its own clock on submission.
        if end > office_today():
            raise click.UsageError("O encerramento não pode ter data futura.")


def check_process_update(body):
    if not isinstance(body, dict):
        return
    _check_process_fields(body, creating=False)
    for key in ("process_number", "client_role", "status"):
        if key in body and (not isinstance(body[key], str) or not body[key].strip()):
            raise click.UsageError(f"Preencha {key} ou omita o campo.")
    # The existing category, dates and other parties require a read on the server.


def check_process_create(body):
    if not isinstance(body, dict):
        raise click.UsageError("Informe os dados do processo.")
    _check_process_fields(body, creating=True)
    importing = body.get("migration_batch_id") is not None
    if importing:
        try:
            batch = UUID(str(body["migration_batch_id"]))
        except ValueError:
            raise click.UsageError("Informe migration_batch_id válido.") from None
        if (
            not batch.int
            or body.get("external_source") != "datajuri"
            or not body.get("external_id")
        ):
            raise click.UsageError("O lote de migração exige origem datajuri e external_id.")
        if body.get("client_id") is None and body.get("client_role", "unknown") != "unknown":
            raise click.UsageError("Sem cliente identificado, use client_role=unknown.")
    elif not body.get("client_id") or body.get("custom_fields") is not None:
        raise click.UsageError("Informe client_id. Campos personalizados exigem lote DataJuri.")
    if body.get("process_category") == "judicial":
        _check_cnj(body.get("process_number"))
        if _ADMINISTRATIVE.intersection(body):
            raise click.UsageError("Remova os campos administrativos do processo judicial.")
    elif body.get("process_category") == "administrative":
        if (
            not body.get("authority_scope")
            or not isinstance(body.get("authority_name"), str)
            or not body["authority_name"].strip()
        ):
            raise click.UsageError(
                "Informe authority_scope e authority_name para o processo administrativo."
            )
        extra = _JUDICIAL.intersection(body)
        if importing and body.get("client_id") is None and body.get("client_role") == "unknown":
            extra.discard("client_role")
        if extra:
            raise click.UsageError("Remova os campos judiciais do processo administrativo.")
    else:
        raise click.UsageError("Informe process_category judicial ou administrative.")
    if (
        body.get("opposing_party_id") is not None
        and body.get("client_id") == body["opposing_party_id"]
    ):
        raise click.UsageError("Cliente e parte contrária devem ser pessoas diferentes.")
    if not importing and body.get("status") in _TERMINAL and not body.get("end_date"):
        raise click.UsageError("Informe end_date para o processo encerrado.")


_TOOLS = {
    "cadastrar_processo": "v1.processes.create",
    "editar_processo": "v1.processes.update",
    "cadastrar_compromisso": "v1.calendar.create_event",
    "editar_compromisso": "v1.calendar.update_event",
    "cadastrar_despesa": "v1.finance.create_expense",
    "parcelar_despesa": "v1.finance.create_expense_installments",
    "editar_despesa": "v1.finance.update_expense",
    "registrar_recebimento_de_honorario": "v1.finance.record_fee_payment",
    "registrar_pagamento_de_despesa": "v1.finance.record_expense_payment",
}


def validate_business(alias, body):
    alias = _TOOLS.get(alias, alias)
    if alias == "v1.processes.create":
        check_process_create(body)
    elif alias == "v1.processes.update":
        check_process_update(body)
    elif alias in ("v1.calendar.create_event", "v1.calendar.update_event"):
        check_event_period(body)
    elif alias in (
        "v1.finance.create_expense",
        "v1.finance.create_expense_installments",
        "v1.finance.update_expense",
        "v1.finance.record_expense_payment",
        "v1.finance.record_fee_payment",
    ) and isinstance(body, dict):
        if alias == "v1.finance.update_expense":
            _check_expense_patch(body)
        elif alias == "v1.finance.create_expense":
            _check_payment_date(body.get("historical_payment"))
        elif alias in ("v1.finance.record_expense_payment", "v1.finance.record_fee_payment"):
            _check_payment_date(body)
        check_expense(body)

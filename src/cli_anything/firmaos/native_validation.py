"""Validate hosted API inputs locally, including the generic MCP envelopes."""

import gzip
import json
import re
from datetime import date
from functools import lru_cache
from importlib.resources import files
from itertools import pairwise
from pathlib import Path

import click

from .core.business_rules import (
    check_event_period,
    check_process_create,
    check_process_update,
    project_revisions,
)
from .core.contracts import local_route, profile_operation, validation_error

_OFFICE = "/api/v1/office/"
_ASAAS = _OFFICE + "finance/hosted-asaas"
_EVENTS = _OFFICE + "calendar/events"
_MANUAL_CREATES = {_EVENTS, _OFFICE + "tasks", _OFFICE + "crm/contacts", _OFFICE + "crm/cases"}
_EVENT_FILTERS = {"start", "end", "event_type", "limit", "offset", "processo_id"}
_CRM_ARCHIVE = {
    _OFFICE + "crm/cases/{case_id}/archive",
    _OFFICE + "crm/contacts/{contact_id}/archive",
}


def _archive_contract(operation):
    # Both hosted CRM handlers require a revision despite their nullable query declaration.
    parameters = [
        {**item, "required": True}
        if item["in"] == "query" and item["name"] == "expected_updated_at"
        else item
        for item in operation["parameters"]
    ]
    return {**operation, "parameters": parameters}


def session_contract(method, path, operation):
    """Complete contracts for the hosted session without changing the OAuth catalog."""
    operation = catalog()["session_operations"].get(f"{method} {path}", operation)
    if method == "POST" and path in _CRM_ARCHIVE:
        return _archive_contract(operation)
    if (method, path) == ("GET", _EVENTS):
        parameters = []
        for item in operation["parameters"]:
            if item["in"] == "query" and item["name"] not in _EVENT_FILTERS:
                continue
            if item["name"] == "event_type":
                item = {**item, "schema": {"type": "string", "enum": ["other"]}}
            parameters.append(item)
        return {
            **operation,
            "parameters": parameters,
            "description": "Consulte compromissos com intervalo de 0 a 366 dias.",
        }
    if accepts_session_key(method, path):
        parameters = [
            {
                **item,
                "schema": {"type": "string", "format": "uuid"},
                "description": "Em --sessao use --chave UUID. O MCP aceita sua própria chave.",
            }
            if item["in"] == "header" and item["name"] == "Idempotency-Key"
            else item
            for item in operation["parameters"]
        ]
        return {**operation, "parameters": parameters}
    if (method, path) == ("PUT", _ASAAS):
        # The handler reads raw JSON so FastAPI never includes the key in its errors.
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["api_key", "account_id", "expected_revision"],
            "properties": {
                "api_key": {
                    "type": "string",
                    "pattern": r"^\$aact_hmlg_[!-~]{1,240}(?![\s\S])",
                    "writeOnly": True,
                },
                "account_id": {"type": "string", "format": "uuid"},
                "expected_revision": {
                    "anyOf": [{"type": "string", "format": "uuid"}, {"type": "null"}]
                },
            },
        }
        return {
            **operation,
            "requestBody": {
                "description": "Use --corpo - ou arquivo privado 0600. Máximo de 4096 bytes.",
                "required": True,
                "content": {"application/json": {"schema": schema}},
            },
        }
    return operation


def accepts_session_key(method, path):
    return method == "POST" and path in _MANUAL_CREATES


def parse_uploads(arquivo):
    parts = []
    for entry in arquivo:
        name, _, source = entry.partition("=")
        if not re.fullmatch(r"[\w.-]+", name) or not source:
            raise click.UsageError("Use --arquivo nome=caminho.")
        parts.append((name, Path(source)))
    if any(not source.is_file() for _, source in parts):
        raise click.UsageError("Confira o arquivo em --arquivo.")
    return parts


def check_session_options(method, path, operation, params, body, key):
    if key is not None:
        if not accepts_session_key(method, path):
            raise click.UsageError(
                "Esta rota com --sessao não usa --chave. Confira o resultado antes de repetir. "
                "Consulte em 'api descrever' se o contrato pede um identificador no corpo."
            )
        _parameters(operation, "header", {"Idempotency-Key": key}, "--chave UUID")
    if (method, path) in {("POST", _EVENTS), ("PUT", _EVENTS + "/{event_id}")}:
        check_event_period(body)
    if (method, path) == ("POST", _OFFICE + "processes"):
        check_process_create(body)
    if (method, path) == ("PUT", _OFFICE + "processes/{process_id}"):
        check_process_update(body)
    if (method, path) == ("GET", _EVENTS):
        span = date.fromisoformat(params["end"]) - date.fromisoformat(params["start"])
        if not 0 <= span.days <= 366:
            raise click.UsageError("Informe um intervalo de 0 a 366 dias nos filtros start e end.")
    if (method, path) == ("PUT", _ASAAS):
        # Match the compact UTF-8 request sent by httpx, including JSON punctuation.
        encoded = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        if len(encoded) > 4096:
            raise click.UsageError("O corpo da conexão Asaas deve ter até 4096 bytes.")


def archive_preview(method, operation, params):
    """Reflect the server's query default, even if archived was omitted."""
    if method == "POST":
        for param in operation.get("parameters", ()):
            if param["in"] == "query" and param["name"] == "archived":
                schema = param["schema"]
                archived = _http_value(params.get("archived", schema["default"]), schema)
                return {"efeito": "arquivar" if archived else "restaurar"}
    return {}


@lru_cache(maxsize=1)
def catalog():
    return project_revisions(
        json.loads(gzip.decompress(files(__package__).joinpath("api.json.gz").read_bytes()))
    )


def _check(schema, value, option):
    document = {"components": {"schemas": catalog()["schemas"]}, **schema}
    error = validation_error(document, value)
    if error is None:
        return
    # ValidationError.message, repr and arbitrary mapping keys may contain private data.
    # Only report field names that came from the bundled schema.
    names = [name for key, name in pairwise(error.absolute_schema_path) if key == "properties"]
    if names:
        option += " " + ".".join(names)
    issue = "valor fora do contrato"
    if error.validator == "required":
        issue = "faltam " + ", ".join(sorted(set(error.validator_value) - error.instance.keys()))
    elif error.validator == "additionalProperties":
        issue = "campo desconhecido"
    elif error.validator == "minimum":
        issue = f"mínimo {error.validator_value}"
    elif error.validator == "maximum":
        issue = f"máximo {error.validator_value}"
    raise click.UsageError(
        f"Contrato local inválido em {option} ({issue}). Consulte firmaos api descrever."
    )


def _http_value(value, schema):
    """Interpret text as its declared HTTP type without changing the outgoing arguments."""
    if not isinstance(value, str):
        return value
    types = {part.get("type") for part in schema.get("anyOf", [schema])}
    if "integer" in types and re.fullmatch(r"-?[0-9]+", value):
        try:
            return int(value)
        except ValueError:  # The interpreter may limit the number of decimal digits.
            return value
    if "boolean" in types and value.lower() in ("true", "false"):
        return value.lower() == "true"
    if "array" in types:
        return [value]  # The single-value form of a repeated query parameter.
    return value


def profile_filters(profile):
    """Expose the extra query restrictions of the hosted office profile."""
    if not profile:
        return {}
    extra = {
        name: {"type": "string", "format": "uuid"} for name in profile.get("required_query", ())
    }
    for name in profile.get("timestamp_query", ()):
        extra[name] = {"type": "string", "format": "date-time"}
    for name, choices in profile.get("query_literal_values", {}).items():
        extra[name] = {"type": "string", "enum": choices}
    return extra


def _parameters(operation, location, values, option, profile=None):
    fields = {p["name"]: p for p in operation.get("parameters", ()) if p["in"] == location}
    schemas = {name: p["schema"] for name, p in fields.items()}
    required = {name for name, p in fields.items() if p.get("required")}
    extra = profile_filters(profile)
    required.update(extra)
    schemas.update(extra)
    if not isinstance(values, dict) or values.keys() - schemas.keys():
        raise click.UsageError(f"Campo desconhecido em {option}. Consulte firmaos api descrever.")
    missing = required - values.keys()
    if missing:
        raise click.UsageError(
            f"Faltam campos em {option}. Informe " + ", ".join(sorted(missing)) + "."
        )
    for name, value in values.items():
        if value is None:
            raise click.UsageError(
                f"Informe um valor em {option} {name} ou omita o campo opcional."
            )
        _check(schemas[name], _http_value(value, schemas[name]), f"{option} {name}")


def validate_request(
    operation, path, query, body, *, form=None, files=(), profile=None, has_json=False
):
    if profile:
        operation = profile_operation(operation, profile, catalog())
        if profile["method"] == "POST" and profile["path"] in _CRM_ARCHIVE:
            operation = _archive_contract(operation)
    _parameters(operation, "path", path, "--rota")
    _parameters(operation, "query", query, "--filtro", profile)
    request = operation.get("requestBody", {})
    content = request.get("content", {})
    if "application/json" in content:
        if files or form:
            raise click.UsageError("Esta operação exige --corpo JSON.")
        if body is None:
            if request.get("required"):
                raise click.UsageError(
                    "O contrato exige --corpo JSON. Consulte firmaos api descrever."
                )
        else:
            _check(content["application/json"]["schema"], body, "--corpo")
    elif "multipart/form-data" in content:
        schema = content["multipart/form-data"]["schema"]
        if "$ref" in schema:
            schema = catalog()["schemas"][schema["$ref"].split("/")[-1]]
        fields = schema["properties"]
        if (
            body is not None
            or files != ["file"]
            or not isinstance(form, dict)
            or "file" in form
            or form.keys() - fields.keys()
        ):
            raise click.UsageError(
                "Para o extrato, use --arquivo file=CAMINHO e --form para os campos do contrato."
            )
        data = {k: _http_value(v, fields[k]) for k, v in form.items()}
        _check(schema, {"file": "", **data}, "--form")
    elif has_json or body is not None or form or files:
        raise click.UsageError(
            "Esta rota não aceita corpo ou formulário. Informe parâmetros de consulta em --filtro."
        )


def validate_alias(spec, args):
    """Only use the bundled operation and schema, never resolve server-provided references."""
    method, path = spec.get("method"), spec.get("path")
    operation = catalog()["operations"].get(f"{method} {path}")
    if operation is None:
        return
    if method == "GET" and args.get("body") is not None:
        raise click.UsageError("Consultas GET usam --filtro.")
    validate_request(
        operation,
        args.get("path_parameters") or {},
        args.get("query") or {},
        args.get("body"),
        form=args.get("form_fields") or {},
        files=[part.get("field") for part in args.get("upload_files") or ()],
        profile=local_route(method, path),
    )

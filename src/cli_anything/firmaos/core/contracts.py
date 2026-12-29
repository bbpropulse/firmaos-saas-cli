"""Offline MCP contracts. The bundled schemas never confer permission to execute."""

import gzip
import json
import re
import unicodedata
from datetime import datetime
from functools import lru_cache
from importlib.resources import files
from itertools import pairwise

import click

from .. import __version__
from .business_rules import project_tool_revision


@lru_cache(maxsize=1)
def _catalog():
    encoded = files("cli_anything.firmaos").joinpath("mcp.json.gz").read_bytes()
    result = json.loads(gzip.decompress(encoded))
    if result.get("format") != 1:
        raise click.UsageError("Versão do catálogo local incompatível. Atualize o CLI.")
    for name, tool in result["tools"].items():
        tool["inputSchema"] = effective_schema(name, tool["inputSchema"])
    return result


def local_alias(alias):
    return _catalog()["aliases"].get(alias)


def grouped_operation(name, data):
    """Resolve a mixed read/write tool using its inner, typed action."""
    group = re.fullmatch(r"processa_([a-z_]+)_v1", name)
    request = data.get("request")
    if not group or not isinstance(request, dict):
        return None
    action = request.get("action")
    if action is None:
        # A group with one Pydantic model can omit its constant action.
        tool = _catalog()["tools"].get(name, {})
        schema = tool.get("inputSchema", {})
        field = schema.get("properties", {}).get("request", {})
        if "discriminator" in field:
            raise click.UsageError("Informe request.action para identificar a operação do grupo.")
        model = schema.get("$defs", {}).get(field.get("$ref", "").split("/")[-1], field)
        action = model.get("properties", {}).get("action", {}).get("const")
    if isinstance(action, str):
        return local_alias(f"v1.{group[1]}.{action}")
    return None


def local_route(method, template):
    return next(
        (
            op
            for op in _catalog()["aliases"].values()
            if op["method"] == method.upper() and op["path"] == template
        ),
        None,
    )


def local_tool(name):
    spec = _catalog()["tools"].get(name)
    if spec is None:
        raise click.UsageError(
            "Ferramenta ausente do catálogo local. Consulte firmaos ferramentas fora da simulação."
        )
    return spec


def valid_key(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", value) is not None


def profile_operation(operation, profile, catalog):
    """Only the MCP uses projected process inputs and mandatory CRM pipelines."""
    route = f"{profile['method']} {profile['path']}"
    return catalog.get("mcp_operations", {}).get(route, operation)


def validate_write(spec, chave, aprovacao, preparar, confirmar, binario=False, *, dry_run=False):
    if preparar and (aprovacao is not None or confirmar):
        raise click.UsageError("Separe a preparação e a execução.")
    if spec["mutating"]:
        if (not (confirmar or preparar or dry_run)) or not chave or binario:
            raise click.UsageError(
                "Para alterar use --chave com --preparar ou --confirmar, sem --binario."
            )
        if not valid_key(chave):
            raise click.UsageError("Use uma --chave de 8 a 128 letras, dígitos ou _ . : -")
    elif chave is not None or preparar or aprovacao is not None or confirmar:
        raise click.UsageError("Esta consulta dispensa as opções de escrita.")


@lru_cache(maxsize=1)
def validator_type():
    from jsonschema import Draft202012Validator, ValidationError, validators

    # JSON Schema accepts 1.0 as an integer. Keep the type sent on the wire
    # exact, including in nested pagination parameters.
    checker = Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int
    )

    def pattern(validator, expression, value, schema):
        # Python re lacks the Unicode property escapes used by CRM SaveView.
        if expression == r"^[\p{L}\p{M}0-9 _()./·-]+$":
            if isinstance(value, str) and (
                not value
                or any(
                    c not in "0123456789 _()./·-" and unicodedata.category(c)[0] not in "LM"
                    for c in value
                )
            ):
                yield ValidationError("Nome de visão inválido.")
            return
        yield from Draft202012Validator.VALIDATORS["pattern"](validator, expression, value, schema)

    return validators.extend(Draft202012Validator, {"pattern": pattern}, type_checker=checker)


@lru_cache(maxsize=1)
def format_checker():
    from jsonschema import FormatChecker

    formats = FormatChecker()

    # jsonschema's default date-time checker depends on an optional package.
    @formats.checks("date-time", raises=ValueError)
    def timestamp(value):
        if not isinstance(value, str):
            return True
        if not re.fullmatch(
            r"\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:[0-5]\d)",
            value,
            re.ASCII,
        ):
            return False
        return datetime.fromisoformat(value.upper()).tzinfo is not None

    return formats


def validation_error(schema, data):
    """Only resolve local references, even when a server supplied the schema."""
    from jsonschema.exceptions import SchemaError
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    try:
        validator = validator_type()(schema, format_checker=format_checker(), registry=Registry())
        return next(validator.iter_errors(data), None)
    except (SchemaError, Unresolvable, RecursionError, re.error) as exc:
        raise click.UsageError("O contrato está incompleto ou inválido.") from exc


_PAGED_TOOLS = {
    "processa_list_approvals",
    "consultar_campos_importados",
    "consultar_painel_de_migracao",
    "prever_reversao_de_lote",
}


def effective_schema(name, schema):
    """Include gateway limits omitted from FastMCP, preserving stricter bounds."""
    if name not in _PAGED_TOOLS:
        return project_tool_revision(name, schema)
    fields = dict(schema.get("properties", {}))
    for key, minimum in (("offset", 0), ("limit", 1)):
        if key in fields:
            field = fields[key]
            fields[key] = {**field, "minimum": max(minimum, field.get("minimum", minimum))}
            if key == "limit":
                fields[key]["maximum"] = min(100, field.get("maximum", 100))
    return {**schema, "properties": fields}


def validate_inputs(name, data, *, schema=None):
    """Apply the same validation to bundled contracts and tools/list."""
    if schema is None:
        schema = local_tool(name)["inputSchema"]
    schema = effective_schema(name, schema)
    if (
        "idempotency_key" in data
        and data["idempotency_key"] is not None
        and not valid_key(data["idempotency_key"])
    ):
        raise click.UsageError("Use uma chave de 8 a 128 letras, dígitos ou _ . : -")
    if "properties" in schema:
        schema = {"additionalProperties": False, **schema}
    error = validation_error(schema, data)
    if error is not None:
        # ValidationError.message and repr include the original value, even for writeOnly.
        path = (
            ".".join(
                field for key, field in pairwise(error.absolute_schema_path) if key == "properties"
            )
            or "argumentos"
        )
        issue = error.validator
        if issue == "required":
            issue = "faltam " + ", ".join(
                sorted(set(error.validator_value) - error.instance.keys())
            )
        if issue == "additionalProperties":
            issue = "campo não reconhecido"
        raise click.UsageError(
            f"Contrato de {name} inválido em {path} ({issue}). Confira firmaos descrever {name}."
        )


def simulation(name, data, confirmar):
    validate_inputs(name, data)
    return {
        "simulacao": True,
        "ferramenta": name,
        "argumentos": data,
        "executar": confirmar,
        "catalogo_cli": __version__,
        "validacao": "Esquema MCP local. Permissões, aprovações e regras do servidor não verificadas.",
        "permissoes_verificadas": False,
    }

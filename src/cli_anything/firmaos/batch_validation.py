"""Local checks shared by JSONL uploads, direct history and GED manifests."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from functools import lru_cache
from uuid import UUID

import click

from .core.contracts import local_tool

_DATE_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:[.,][0-9]+)?)?(?:[Zz]|[+-][0-9]{2}:?[0-5][0-9])?"
)


# Rust str::trim in the SaaS (Pydantic) follows Unicode White_Space.
# Python's bare .strip() also removes U+001C..U+001F, changing field lengths,
# canonical byte counts and the external IDs used to detect duplicates.
_WHITESPACE = (
    "\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


@lru_cache
def _validator(model):
    from jsonschema import Draft202012Validator

    tool = {
        "HostedDocumentUploadRequest": "preparar_envio_documento",
        "HistoricalRow": "aplicar_lote_migracao_historica",
        "DirectHistoricalRow": "importar_movimentacoes_historicas",
    }[model]
    return Draft202012Validator(local_tool(tool)["inputSchema"]["$defs"][model])


def _validate(row, model, label):
    # The packaged schema supplies required fields, lengths, enums and nullability.
    # Never echo validation errors containing the user's data.
    validator = _validator(model)
    error = next(validator.iter_errors(row), None)
    if error:
        field = error.path[0] if error.path else None
        if field in validator.schema["properties"]:
            raise click.UsageError(f"{label} com campo inválido ({field}).")
        raise click.UsageError(f"{label} com campos ausentes ou desconhecidos.")
    for field, value in row.items():
        if value is None:
            continue
        try:
            if "\x00" in value:
                raise ValueError
            value.encode()
            if field.endswith("_id") and field != "external_id":
                # UUID() strips misplaced hyphens and braces that the SaaS rejects.
                # Accept only the compact, hyphenated, braced or URN wire formats.
                parsed = UUID(value)
                if value.lower() not in (
                    parsed.hex,
                    str(parsed),
                    "{" + str(parsed) + "}",
                    parsed.urn,
                ):
                    raise ValueError
            elif field == "document_date":
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                    raise ValueError
                date.fromisoformat(value)
            elif field in ("event_date", "protocol_at"):
                if not _DATE_TIME.fullmatch(value):
                    raise ValueError
                instant = datetime.fromisoformat(value.upper())
                if field == "event_date":
                    if "T" not in value or instant.tzinfo is None:
                        raise ValueError
                    instant.astimezone(UTC)
        except (ValueError, OverflowError):
            raise click.UsageError(f"{label} com campo inválido ({field}).") from None


def validate_history_row(row: dict, position: int, *, direct: bool = False) -> dict:
    label = f"Linha {position}"
    # Mirror strip_whitespace for free text, without changing what goes over the wire.
    clean = {
        k: v.strip(_WHITESPACE)
        if k in ("title", "source_author", "description", "external_id") and isinstance(v, str)
        else v
        for k, v in row.items()
    }
    _validate(clean, "DirectHistoricalRow" if direct else "HistoricalRow", label)
    if clean["kind"] == "publication" and (
        not clean.get("description")
        or (not direct and clean.get("event_type", "other") != "other")
        or len("Publicação histórica · " + clean["title"]) > 255
    ):
        raise click.UsageError(
            f"{label} com publicação inválida. Confira título, tipo e descrição."
        )
    if not direct:
        # HistoricalRow.model_dump_json() determines server-side page boundaries.
        # Normalize the copy used for sizing, preserving the exact uploaded bytes.
        clean.setdefault("event_type", "other")
        clean.setdefault("description", None)
        if clean.get("source_author") is None:
            clean.pop("source_author", None)
        clean["process_id"] = str(UUID(clean["process_id"]))
        instant = datetime.fromisoformat(clean["event_date"].upper()).astimezone(UTC)
        clean["event_date"] = instant.isoformat().replace("+00:00", "Z")
    return clean


def validate_document(info):
    _validate(info, "HostedDocumentUploadRequest", "Documento")
    if (
        not info["name"].strip()
        or not info["filename"].strip()
        or any(ch in "/\\" or ord(ch) < 32 for ch in info["filename"])
    ):
        raise click.UsageError("Nome ou arquivo inválido no documento.")

"""Validate the two CSV formats served by the commercial workspace."""

import csv
import io

from .core.mcp import Failure

SALES = (
    "Negócio",
    "Ciclo",
    "Código",
    "Etapa",
    "Resultado",
    "Valor atual em centavos",
    "Criação UTC",
    "Entrada na etapa UTC",
    "Ganho UTC",
)
PIPELINE = (
    "Cartão",
    "Ciclo",
    "Funil",
    "Código",
    "Etapa",
    "Resultado",
    "Valor em centavos",
    "Equipe",
    "Responsável",
    "Serviço",
    "Entrada na etapa UTC",
)
_INVALID = "O CSV do CRM diverge das colunas ou do número de registros esperado."


def verify(text, columns, count):
    try:
        if not isinstance(text, str) or "\0" in text:
            raise ValueError
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=";", strict=True)
        if tuple(next(rows)) != columns:
            raise ValueError
        for _ in range(count):
            row = next(rows)
            if len(row) != len(columns) or not row[0].strip():
                raise ValueError
        if next(rows, None) is not None:
            raise ValueError
    except (StopIteration, ValueError, csv.Error):
        raise Failure(_INVALID, 4) from None


def pipeline_page(result, query):
    total = result.get("total") if isinstance(result, dict) else None
    if type(total) is not int or total < 0:
        raise Failure("O funil não informou um total válido.", 4)
    limit, offset = query.get("limit", 100), query.get("offset", 0)
    count = min(limit, max(0, total - offset))
    text = result.get("csv")
    if isinstance(text, str):
        text = text.removeprefix("\ufeff")
    verify(text, PIPELINE, count)
    try:
        data = text.encode("utf-8-sig")
    except UnicodeError:
        raise Failure(_INVALID, 4) from None
    return data, {
        "exportados": count,
        "total": total,
        "offset": offset,
        "limit": limit,
        "proximo_offset": offset + count if offset + count < total else None,
    }

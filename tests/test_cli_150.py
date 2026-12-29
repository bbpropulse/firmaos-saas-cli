"""Regression coverage for interactive paths and SaaS calendar/finance rules."""

import json
import os
from datetime import date, timedelta

import click
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli as entry
from cli_anything.firmaos.core import business_rules as rules


@pytest.mark.parametrize("quoted", [False, True])
def test_repl_reads_requested_file_when_similar_file_exists(tmp_path, monkeypatch, quoted):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "Dados" / "tarefa.json"
    path.parent.mkdir()
    if os.name != "nt":
        path = tmp_path / r"Dados\tarefa.json"
    path.write_text('{"title":"selecionada"}')
    (tmp_path / "Dadostarefa.json").write_text('{"title":"outra"}')
    source = r'@"Dados\tarefa.json"' if quoted else r"@Dados\tarefa.json"
    result = CliRunner().invoke(
        entry.cli,
        ["--json", "--dry-run", "repl"],
        input=f"tarefas criar --dados {source} --chave cli-teste-0001\nsair\n",
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["argumentos"]["dados"]["title"] == "selecionada"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (r"C:\dados\novo.pdf", r"C:\dados\novo.pdf"),
        (r'@"C:\meus arquivos\a.json"', r"@C:\meus arquivos\a.json"),
        (r'@"\\servidor\dir\nome novo.txt"', r"@\\servidor\dir\nome novo.txt"),
        (r"\\servidor\nome.txt", r"\\servidor\nome.txt"),
        (r"arquivo\ com\ espaços", "arquivo com espaços"),
        ('\'{"title":"Exemplo"}\'', '{"title":"Exemplo"}'),
        (r'"{\"title\":\"Exemplo\"}"', '{"title":"Exemplo"}'),
    ],
)
def test_repl_splitting(line, expected):
    assert entry._split_line(line) == [expected]


def test_repl_rejects_incomplete_quoted_path():
    with pytest.raises(ValueError):
        entry._split_line(r'@"C:\dados\novo')


@pytest.mark.parametrize(
    "alias",
    [
        "registrar_recebimento_de_honorario",
        "v1.finance.record_fee_payment",
        "registrar_pagamento_de_despesa",
        "v1.finance.record_expense_payment",
    ],
)
def test_payment_rules_use_office_date(alias, monkeypatch):
    day = date(2026, 1, 2)
    monkeypatch.setattr(rules, "office_today", lambda: day)
    for value in ["-10.00", "0", 0, "0.001", "10000000000000.00"]:
        with pytest.raises(click.UsageError):
            rules.validate_business(alias, {"amount": value})
    rules.validate_business(alias, {"amount": "0.01", "payment_date": day.isoformat()})
    with pytest.raises(click.UsageError):
        rules.validate_business(
            alias, {"amount": "10.00", "payment_date": (day + timedelta(days=1)).isoformat()}
        )


def test_historical_and_patch():
    with pytest.raises(click.UsageError):
        rules.validate_business(
            "cadastrar_despesa",
            {"amount": 150, "historical_payment": {"payment_date": "2099-02-01"}},
        )
    rules.validate_business(
        "v1.finance.create_expense",
        {"amount": 150, "historical_payment": {"payment_date": "2001-01-01"}},
    )
    revision = {"expected_updated_at": "2026-10-10T01:00:00Z"}
    for body in [
        revision,
        {**revision, "duplicate_confirmation": {}},
        {**revision, "category": None},
        {**revision, "description": "   "},
    ]:
        with pytest.raises(click.UsageError):
            rules.validate_business("editar_despesa", body)
    rules.validate_business("editar_despesa", {**revision, "notes": None})


def test_event_day_in_recife():
    day = {
        "all_day": True,
        "start_at": "2026-01-01T03:00:00Z",
        "end_at": "2026-01-02T00:00:00-03:00",
    }
    rules.validate_business("cadastrar_compromisso", day)
    rules.check_event_period({**day, "all_day": False, "start_at": "2026-01-01T10:00:00Z"})
    for patch in [{"start_at": "2026-01-01T00:00:00Z"}, {"end_at": "2026-01-02T03:00:00.001Z"}]:
        with pytest.raises(click.UsageError, match="meia-noite"):
            rules.validate_business("editar_compromisso", {**day, **patch})
        with pytest.raises(click.UsageError):
            rules.check_event_period({"all_day": True, **patch})

"""Preflight both historical paths and retry only a definitively refused group."""

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from click.testing import CliRunner

from cli_anything.firmaos import firmaos_cli, native_session
from cli_anything.firmaos.batches import digest
from cli_anything.firmaos.batches_history_receipts import DIRECT
from cli_anything.firmaos.core.mcp import Failure

PROCESS = UUID("abcdef01-2345-4678-9abc-def012345678")
ROW = {
    "kind": "movement",
    "external_id": "1",
    "title": "Título privado",
    "process_id": str(PROCESS),
    "event_date": "2026-08-01T08:00:00Z",
}
REFUSAL = "FirmaOS API returned HTTP 403: Sem acesso de escrita ao processo solicitado."


def lines(count):
    return [{**ROW, "external_id": str(i)} for i in range(1, count + 1)]


@pytest.fixture
def cli(monkeypatch):
    class Transport:
        def __init__(self):
            self.office = {"escritorio_id": str(uuid4()), "conexao_migracao_id": str(uuid4())}
            self.calls = []
            self.writes = []
            self.responses = []

        def close(self):
            pass

        def call(self, name, data):
            self.calls.append(name)
            if name == "consultar_escritorio_atual":
                return self.office
            assert name == DIRECT
            self.writes.append(data)
            if self.responses and (error := self.responses.pop(0)):
                raise error
            size = len(data["rows"])
            return {
                "migration_id": str(uuid4()),
                "total_rows": size,
                "inserted": size,
                "already_present": 0,
                "publication_count": 0,
            }

        def run(self, *args, dry=False, code=0, data=None):
            runner = CliRunner()
            flags = ["--json", "--dry-run"] if dry else ["--json"]
            result = runner.invoke(
                firmaos_cli.cli, [*flags, "historico", *args], input=json.dumps(data)
            )
            assert result.exit_code == code, (result.output[-500:], result.exception)
            return result

        def direct(self, *args, data=None, origin="legado", **kwargs):
            result = self.run(
                "importar",
                "-",
                "--confirmar",
                "--origem",
                origin,
                *args,
                data=data if data is not None else [ROW],
                **kwargs,
            )
            if result.exit_code == 2:
                return result.stderr
            report = json.loads(result.stdout)
            if "receipt_file" in report:
                file = Path(report["receipt_file"])
                assert json.loads(file.read_text()) == report
                assert ROW["title"] not in file.read_text()
            return report

    client = Transport()
    monkeypatch.setattr(firmaos_cli, "McpClient", lambda *a, **kw: client)
    return client


@pytest.mark.parametrize(
    "value",
    [
        f"{PROCESS}-",
        f"{{{PROCESS}",
        f"{PROCESS}}}",
        f"{{{PROCESS.hex}}}",
        str(PROCESS).replace("-", "", 1),
        "urn:uuid:" + PROCESS.hex,
    ],
)
def test_preflight_rejects_malformed_uuid_on_line_501_before_network(
    cli, tmp_path, monkeypatch, value
):
    def unexpected(*args):
        pytest.fail("Leitura da sessão antes da validação completa")

    monkeypatch.setattr(native_session, "read_session", unexpected)
    rows = lines(501)
    rows[-1]["process_id"] = value
    source = tmp_path / "historico.jsonl"
    source.write_text("".join(json.dumps(row) + "\n" for row in rows))
    for dry in (True, False):
        for command in ("importar", "enviar"):
            args = ["--sessao", str(tmp_path / "sessao")] if command == "enviar" else []
            result = cli.run(
                command, str(source), "--origem", "arquivo", "--confirmar", *args, dry=dry, code=2
            )
            assert "Linha 501" in result.stderr and "process_id" in result.stderr
            assert value not in result.output
    assert not cli.calls


def test_pydantic_uuid_spellings_keep_original_bytes_and_original_idempotency_key(cli):
    forms = [str(PROCESS), str(PROCESS).upper(), PROCESS.hex, PROCESS.urn, f"{{{PROCESS}}}"]
    rows = [{**ROW, "external_id": str(i), "process_id": v} for i, v in enumerate(forms)]
    cli.direct(data=rows)
    data = {"source_system": "legado", "confirm": True, "rows": rows}
    assert cli.writes == [{**data, "idempotency_key": "history." + digest(data)}]


def test_retry_keeps_completed_prefix_and_changes_only_refused_batch(cli):
    data = lines(1001)
    cli.responses = [None, Failure(REFUSAL, 4)]
    refused = cli.direct(data=data, code=4)
    key = cli.writes[-1]["idempotency_key"]
    assert (refused["next_item"], refused["next_batch"]) == (501, 2)
    assert refused["attempt"] == {
        "number": 0,
        "outcome": "refused",
        "http_status": 403,
        "idempotency_key": key,
    }
    retry = ["--nova-tentativa", refused["receipt_file"]]
    preview = cli.direct(*retry, data=data, dry=True)
    assert preview["start_batch"] == 2 and preview["batch_sizes"] == [500, 1]
    assert cli.calls == ["consultar_escritorio_atual", DIRECT, DIRECT]
    done = cli.direct(*retry, data=data)
    assert done["batches"][0] == refused["batches"][0]
    assert [r["rows"][0]["external_id"] for r in cli.writes] == ["1", "501", "501", "1001"]
    assert cli.writes[2] == {**cli.writes[1], "idempotency_key": key + ".retry.1"}
    assert ".retry." not in cli.writes[3]["idempotency_key"]
    assert done["next_batch"] is None and done["next_item"] is None
    assert "attempt" not in done and not done["interrupted"]
    cli.direct("--nova-tentativa", done["receipt_file"], data=data, code=2)
    assert len(cli.writes) == 4


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("Conexão perdida", 5),
        ("Sem autorização", 3),
        ("FirmaOS API returned HTTP 409: Consulte o resultado antes de repetir a operação.", 4),
        ("FirmaOS API returned HTTP 503: indisponível.", 4),
    ],
)
def test_ambiguous_retry_preserves_key_and_rejects_new_attempt(cli, message, code):
    cli.responses = [Failure(REFUSAL, 4), Failure(message, code)]
    rejected = cli.direct(code=4)
    retry = ["--nova-tentativa", rejected["receipt_file"]]
    lost = cli.direct(*retry, code=code)
    assert lost["needs_review"] and lost["attempt"]["outcome"] == "unconfirmed"
    assert lost["attempt"]["idempotency_key"] == cli.writes[1]["idempotency_key"]
    calls = cli.calls.copy()
    cli.direct("--nova-tentativa", lost["receipt_file"], code=2)
    assert cli.calls == calls
    cli.direct(*retry)
    assert cli.writes[1] == cli.writes[2]


def test_subsequent_refusals_are_bound_to_correct_page_and_attempt(cli):
    data = lines(501)
    cli.responses = [Failure(REFUSAL, 4), Failure(REFUSAL, 4), None, Failure(REFUSAL, 4)]
    first = cli.direct(data=data, code=4)
    second = cli.direct("--nova-tentativa", first["receipt_file"], data=data, code=4)
    third = cli.direct("--nova-tentativa", second["receipt_file"], data=data, code=4)
    done = cli.direct("--nova-tentativa", third["receipt_file"], data=data)
    keys = [r["idempotency_key"] for r in cli.writes]
    assert keys[1:3] == [keys[0] + ".retry.1", keys[0] + ".retry.2"]
    assert keys[4] == keys[3] + ".retry.1"
    assert done["batches"][0] == third["batches"][0]


def test_invalid_receipts_and_edited_inputs_fail_before_network(cli, tmp_path):
    data = lines(501)
    cli.responses = [None, Failure(REFUSAL, 4)]
    refused = cli.direct(data=data, code=4)
    calls = cli.calls.copy()
    file = tmp_path / "changed.json"
    batch = refused["batches"][0]
    for patch in [
        {"next_batch": 1},
        {"next_item": 1},
        {"rows": 500},
        {"office_id": "bad"},
        {"tool": "outra"},
        {"interrupted": False},
        {"needs_review": True},
        {"batches": []},
        {"batches": [{**batch, "inserted": 501}]},
        {"batches": [{**batch, "idempotency_key": refused["attempt"]["idempotency_key"]}]},
        {"attempt": {**refused["attempt"], "idempotency_key": "outra-chave"}},
        {"attempt": {**refused["attempt"], "number": True}},
        {"attempt": {**refused["attempt"], "http_status": 500}},
    ]:
        file.write_text(json.dumps({**refused, **patch}))
        cli.direct("--nova-tentativa", str(file), data=data, code=2)
    retry = ["--nova-tentativa", refused["receipt_file"]]
    cli.direct(*retry, data=data[::-1], code=2)
    cli.direct(*retry, data=data, origin="outra", code=2)
    data[-1]["title"] = "Atualizado"
    cli.direct(*retry, data=data, code=2)
    assert cli.calls == calls


@pytest.mark.parametrize("field", ["escritorio_id", "conexao_migracao_id"])
def test_retry_requires_same_office_and_oauth_connection(cli, field):
    cli.responses = [Failure(REFUSAL, 4)]
    refused = cli.direct(code=4)
    cli.office[field] = str(uuid4())
    result = cli.run(
        "importar",
        "-",
        "--origem",
        "legado",
        "--confirmar",
        "--nova-tentativa",
        refused["receipt_file"],
        data=[ROW],
        code=1,
    )
    assert "conexão" in result.stderr
    assert len(cli.writes) == 1


def test_ordinary_direct_import_needs_no_chat_connection_but_retry_cannot_change_scope(cli):
    cli.office.pop("conexao_migracao_id")
    cli.responses = [Failure(REFUSAL, 4)]
    refused = cli.direct(code=4)
    cli.direct("--nova-tentativa", refused["receipt_file"], code=2)
    assert len(cli.writes) == 1


def test_only_rolled_back_source_conflict_allows_a_new_direct_key(cli):
    cli.responses = [
        Failure("FirmaOS API returned HTTP 409: Registro histórico de origem divergente.", 4)
    ]
    refused = cli.direct(code=4)
    assert refused["attempt"]["http_status"] == 409
    assert refused["attempt"]["outcome"] == "refused"
    cli.direct("--nova-tentativa", refused["receipt_file"])
    assert cli.writes[-1]["idempotency_key"] == cli.writes[0]["idempotency_key"] + ".retry.1"


@pytest.mark.parametrize("separator", ["\x1c", "\x1d", "\x1e", "\x1f"])
def test_delimited_history_validates_server_length_before_any_send(cli, tmp_path, separator):
    items = lines(501)
    items[-1]["title"] = "T" * 255 + separator
    path = tmp_path / "export.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in items))
    for dry in (True, False):
        for command in ("importar", "enviar"):
            options = ["--sessao", str(tmp_path / "session")] if command == "enviar" else []
            err = cli.run(
                command, str(path), "--origem", "teste", "--confirmar", *options, dry=dry, code=2
            )
            assert "Linha 501" in err.stderr and "title" in err.stderr
    assert cli.calls == []


def test_lowercase_utc_and_real_unicode_spaces_match_history_service(cli, tmp_path):
    from cli_anything.firmaos.batch_validation import validate_history_row

    sample = {**ROW, "title": "\u2000" + "T" * 255 + "\u3000", "event_date": "2026-01-01T09:30:00z"}
    normalized = validate_history_row(sample, 1)
    assert normalized["title"] == "T" * 255 and normalized["event_date"].endswith("Z")
    path = tmp_path / "export.jsonl"
    path.write_text(json.dumps(sample) + "\n")
    for command in ("importar", "enviar"):
        cli.run(command, str(path), "--origem", "teste", dry=True)
    assert not cli.calls
    cli.direct(data=[sample])
    assert cli.writes[0]["rows"] == [sample]

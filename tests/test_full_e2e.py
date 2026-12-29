"""The installed CLI must work outside the repository and without a real account."""

import json
import os
import shutil
import subprocess
import sys

import pytest


def _resolve_cli(name):
    binary = shutil.which(name)
    if os.getenv("CLI_ANYTHING_FORCE_INSTALLED") == "1":
        assert binary, name
        print("[_resolve_cli] Using installed command:", binary)
    return [binary] if binary else [sys.executable, "-m", "cli_anything.firmaos"]


def run(tmp_path, *args, name="firmaos", stdin=None):
    env = {
        **os.environ,
        "FIRMAOS_CLI_HOME": str(tmp_path / "sessions"),
        "FIRMAOS_CLI_STORAGE": "keyring" if os.name == "nt" else "file",
        "PYTHONUTF8": "1",
    }
    if os.getenv("CLI_ANYTHING_FORCE_INSTALLED") == "1":
        env.pop("PYTHONPATH", None)
    return subprocess.run(
        [*_resolve_cli(name), *args],
        input=stdin,
        check=False,
        capture_output=True,
        timeout=20,
        cwd=tmp_path,
        env=env,
        text=True,
        encoding="utf-8",
    )


class TestCLISubprocess:
    @pytest.mark.parametrize(
        "name", ["firmaos", "firmaos-saas-cli", "cli-anything-firmaos", "firmaos-saas"]
    )
    def test_installed(self, tmp_path, name):
        res = run(tmp_path, "--help", name=name)
        assert res.returncode == 0 and "tarefas" in res.stdout and "login" in res.stdout
        res = run(tmp_path, "--json", "status", name=name)
        assert res.returncode == 0 and not json.loads(res.stdout)["authenticated"]

    def test_dry_run(self, tmp_path):
        source = tmp_path / "payload.json"
        source.write_text(
            '{"title":"Tarefa fictícia","approval_token":"never-output-this"}', encoding="utf-8"
        )
        res = run(
            tmp_path,
            "--json",
            "--dry-run",
            "tarefas",
            "criar",
            "--dados",
            "@" + str(source),
            "--chave",
            "exemplo-01",
            "--confirmar",
        )
        assert res.returncode == 0 and "never-output-this" not in res.stdout
        result = json.loads(res.stdout)
        args = result["argumentos"]
        assert args["dados"]["title"] == "Tarefa fictícia"
        assert args["prepare"] is False and args["confirm"] is True
        assert result["permissoes_verificadas"] is False
        assert not (tmp_path / "sessions").exists()
        print(source, source.stat().st_size)

    def test_installed_routes(self, tmp_path):
        result = run(tmp_path, "--json", "web", "abrir", "tarefas", "--url-only")
        assert json.loads(result.stdout)["url"] == "https://app.firmaos.com.br/app/tarefas"
        result = run(tmp_path, "--json", "api", "listar")
        assert len(json.loads(result.stdout)) > 700

    def test_shell(self, tmp_path):
        res = run(
            tmp_path, "--json", "--dry-run", stdin="processos listar --categoria judicial\nsair\n"
        )
        assert json.loads(res.stdout)["argumentos"]["categoria"] == "judicial"
        for first in ["'bad quote", "--perfil outro", "--json repl"]:
            res = run(
                tmp_path, "--json", "--dry-run", stdin=first + "\ntarefas criar --confirmar\n"
            )
            assert res.returncode != 0 and not res.stdout
            assert json.loads(res.stderr)["codigo"] == 2

    def test_missing_session(self, tmp_path):
        res = run(tmp_path, "--json", "quem-sou")
        assert res.returncode == 3 and "login" in json.loads(res.stderr)["erro"]
        assert "Traceback" not in res.stderr

    def test_installed_private_exports_and_batches(self, tmp_path):
        path = tmp_path / "nao-gravar.json"
        preview = run(
            tmp_path,
            "--json",
            "--dry-run",
            "exportar",
            "campos-importados",
            "tasks",
            "--saida",
            str(path),
        )
        assert not preview.returncode and not path.exists()
        assert json.loads(preview.stdout)["permissoes_verificadas"] is False
        invalid = run(
            tmp_path,
            "--json",
            "--dry-run",
            "lote",
            "enviar",
            "v1.tasks.list",
            "-",
            stdin='{"body":{}}',
        )
        assert invalid.returncode == 2 and not invalid.stdout
        tasks = run(
            tmp_path,
            "--json",
            "--dry-run",
            "lote",
            "enviar",
            "v1.tasks.create",
            "-",
            "--preparar",
            stdin='{"body":{"title":"Teste"}}',
        )
        assert json.loads(tasks.stdout)["batch_sizes"] == [1]

    def test_installed_history_preview(self, tmp_path):
        path = tmp_path / "manifesto.jsonl"
        path.write_text(
            json.dumps(
                {
                    "kind": "movement",
                    "external_id": "a",
                    "title": "Teste local",
                    "event_date": "2023-08-01T10:00:00-03:00",
                    "process_id": "00000000-0000-4000-8000-000000000001",
                }
            )
        )
        result = run(tmp_path, "--json", "--dry-run", "historico", "enviar", str(path))
        assert not result.returncode and json.loads(result.stdout)["total_rows"] == 1
        assert not (tmp_path / "sessions").exists()

    def test_installed_release_guards(self, tmp_path):
        result = run(
            tmp_path,
            "--json",
            "--dry-run",
            "processos",
            "criar",
            "--dados",
            '{"type":"Teste"}',
            "--chave",
            "exemplo-001",
        )
        assert result.returncode == 2 and "process_category" in json.loads(result.stderr)["erro"]
        result = run(tmp_path, "--json", "web", "abrir", "atendimentos/indicators", "--url-only")
        assert result.returncode == 0
        assert json.loads(result.stdout)["url"].endswith("/app/atendimentos?section=indicators")
        session = str(tmp_path / "missing")
        ref = "00000000-0000-4000-8000-000000000042"
        base = [
            "--json",
            "--dry-run",
            "api",
            "executar",
            "POST",
            "/api/v1/office/tasks/{task_id}/archive",
            "--sessao",
            session,
            "--escritorio",
            ref,
            "--rota",
            "task_id=" + ref,
            "--filtro",
            "expected_updated_at=2026-12-01T12:00:00Z",
        ]
        result = run(tmp_path, *base, "--corpo", '{"archived":false}')
        assert result.returncode == 2 and "--filtro" in json.loads(result.stderr)["erro"]
        result = run(tmp_path, *base, "--filtro", "archived=false")
        assert result.returncode == 0 and json.loads(result.stdout)["efeito"] == "restaurar"

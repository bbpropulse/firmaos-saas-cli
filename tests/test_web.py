import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

import click
import pytest
from click.testing import CliRunner

from cli_anything.firmaos import web

ID = "ea62eeab-8544-4f9b-8600-7cce44506038"


@pytest.fixture
def browser(monkeypatch):
    handler = Mock(return_value=True)
    monkeypatch.setattr(web.webbrowser, "open_new_tab", handler)
    return handler


def invoke(*args, client=None, as_json=False, dry_run=False):
    group = click.Group()
    web.register(group)
    obj = {
        "json": as_json,
        "client": client or Mock(side_effect=AssertionError),
        "emit": lambda data: click.echo(json.dumps(data)),
        "dry_run": dry_run,
    }
    return CliRunner().invoke(group, ["web", *args], obj=obj, catch_exceptions=False)


def test_catalog_matches_maintained_ui_routes():
    node = shutil.which("node")
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if not node or not scripts.exists():
        pytest.skip("A atualização precisa do monorepositório e de Node.")
    major = int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"]))
    if major < 24:
        pytest.skip("A geração do catálogo requer Node 24+.")
    subprocess.run([node, scripts / "generate_web_catalog.mjs", "--check"], check=True)


def test_offline_listing_does_not_infer_permissions_or_show_dedicated_pages(browser):
    result = invoke("listar", as_json=True)
    routes = json.loads(result.stdout)
    names = {row["nome"] for row in routes}
    assert len(routes) == len(names)
    assert {"processos", "atendimentos/inbox", "tarefas/kanban", "portal"} <= names
    assert names.isdisjoint({"drive", "operacao", "comunicacao", "assinaturas"})
    assert "notificacoes" in invoke("listar", "Notificações").stdout
    assert "financeiro/conciliacao" in invoke("listar", "conciliacao").stdout
    central = json.loads(invoke("listar", "--escopo", "central", as_json=True).stdout)
    assert all(row["escopo"] == "central" for row in central)
    assert "plataforma/escritorios" in {r["nome"] for r in central}
    browser.assert_not_called()


def test_catalog_links_keep_fixed_origin_and_safe_parameters(browser):
    for route in web._CATALOG.values():
        result = invoke("abrir", route.nome, "--url-only", "--offline")
        assert result.exit_code == 0
        assert result.stdout.strip() == web.ORIGIN + route.caminho
        if route.detalhe:
            url = invoke("abrir", route.nome, "--id", ID, "--url-only").stdout.strip()
            assert urlsplit(url).hostname == "app.firmaos.com.br"
            assert ID in url
    browser.assert_not_called()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["inicio"], "/app/escritorio/casa-1"),
        (["tarefas", "--id", ID], "/app/escritorio/casa-1/tarefas?task_id=" + ID),
        (["processos", "--id", ID], "/app/escritorio/casa-1/processos/" + ID),
        (["financeiro/extrato"], "/app/escritorio/casa-1/financeiro?tab=extrato"),
        (["atendimentos/pipeline"], "/app/escritorio/casa-1/atendimentos?section=pipeline"),
        (["atendimentos/board"], "/app/escritorio/casa-1/atendimentos?section=board"),
        (["portal"], "/app/escritorio/casa-1/portal"),
    ],
)
def test_share_slug_without_passing_oauth_to_browser(browser, args, expected):
    client = Mock()
    client.return_value.call.return_value = {"endereco": "casa-1", "private": "not-for-browser"}
    result = invoke("abrir", *args, "--atual", as_json=True, client=client)
    client.return_value.call.assert_called_once_with("consultar_escritorio_atual", {})
    assert json.loads(result.stdout) == {"url": web.ORIGIN + expected, "aberto": True}
    browser.assert_called_once_with(web.ORIGIN + expected)
    offline = invoke("abrir", *args, "--escritorio", "casa-1", "--url-only")
    assert offline.stdout.strip() == web.ORIGIN + expected
    assert browser.call_count == 1


@pytest.mark.parametrize(
    "args",
    [
        ["https://example.invalid"],
        ["//example.invalid"],
        ["tarefas?token=1"],
        ["tarefas", "--escritorio", "abc/../../d"],
        ["tarefas", "--escritorio", "a" * 49],
        ["tarefas", "--escritorio", "a--b"],
        ["tarefas", "--escritorio", "abc", "--atual"],
        ["tarefas", "--id", "1"],
        ["escritorios", "--escritorio", "abc"],
        ["plataforma/entregas", "--atual"],
        ["conexoes-mcp", "--id", ID],
    ],
)
def test_reject_unsupported_target_without_opening_or_fetching(browser, args):
    assert invoke("abrir", *args).exit_code == 2
    browser.assert_not_called()


@pytest.mark.parametrize("slug", [None, "abc?token=123", "sensitive-data\n", False])
def test_never_fall_back_to_a_different_workspace(browser, slug):
    client = Mock()
    client.return_value.call.return_value = {"endereco": slug}
    assert invoke("abrir", "clientes", "--atual", client=client).exit_code != 0
    browser.assert_not_called()


def test_browser_failure_suggests_url_only(browser):
    browser.return_value = False
    result = invoke("abrir", "conexoes-mcp")
    assert result.exit_code == 1 and "--url-only" in result.output


def test_global_dry_run_never_opens_the_browser(browser):
    simulation = invoke("abrir", "tarefas", dry_run=True, as_json=True)
    assert json.loads(simulation.stdout) == {"url": web.ORIGIN + "/app/tarefas", "aberto": False}
    online = invoke("abrir", "tarefas", "--atual", dry_run=True)
    assert online.exit_code == 2 and "--escritorio" in online.output
    browser.assert_not_called()


def test_catalog_expands_nested_optional_paths_and_pairs_methods(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if not scripts.is_dir():
        pytest.skip("Os geradores só estão disponíveis no monorepositório.")
    monkeypatch.syspath_prepend(str(scripts))
    import hosted_paths

    samples = set(hosted_paths._expand("/api/v1/x/(a|b)(?:/(?:review|confirm))?"))
    assert samples == {
        f"/api/v1/x/{first}{last}" for first in ("a", "b") for last in ("", "/review", "/confirm")
    }
    monkeypatch.setattr(
        hosted_paths,
        "examples",
        lambda: [(sample, "get") for sample in samples] + [("/api/v1/x/b", "post")],
    )
    routes = hosted_paths.hosted_operations(
        {
            "/api/v1/x/a": ["get"],
            "/api/v1/x/{id}": ["get", "post"],
            "/api/v1/x/{id}/{action}": ["get"],
            "/api/v1/no-match": ["get"],
        }
    )
    assert routes["/api/v1/x/a", "get"] == {"/api/v1/x/a"}
    assert routes["/api/v1/x/{id}", "get"] == {"/api/v1/x/b"}
    assert routes["/api/v1/x/{id}", "post"] == {"/api/v1/x/b"}
    assert len(routes["/api/v1/x/{id}/{action}", "get"]) == 4
    assert len(routes) == 4


@pytest.mark.parametrize(
    "area,query,mode",
    [
        ("atendimentos", "section", "tasks"),
        ("atendimentos", "section", "indicators"),
        ("tarefas", "tasks_view", "reviews"),
        ("tarefas", "tasks_view", "archived"),
        ("tarefas", "tasks_view", "fatal"),
    ],
)
def test_internal_views_and_workspace_urls(browser, area, query, mode):
    for opts, prefix in (([], "/app"), (["--escritorio", "teste"], web.OFFICE_PREFIX + "/teste")):
        response = invoke("abrir", f"{area}/{mode}", *opts, "--url-only", as_json=True)
        assert response.exit_code == 0
        assert json.loads(response.stdout) == {
            "aberto": False,
            "url": web.ORIGIN + f"{prefix}/{area}?{query}={mode}",
        }
    browser.assert_not_called()

"""Check what actually ships in the package against the release inventory."""

import csv
from pathlib import Path

import pytest

from cli_anything.firmaos import native
from cli_anything.firmaos.core.contracts import _catalog, local_route, local_tool


def test_saas_release_inventory():
    inventory = Path(__file__).resolve().parents[1] / "docs/paridade.csv"
    if not inventory.is_file():
        pytest.skip("O inventário faz parte do repositório.")
    with inventory.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    api = {row["method"] + " " + row["path"] for row in rows if row["in_cli_api"] == "True"}
    assert len(api) == 744 and api == native.catalog()["operations"].keys()
    aliases = {
        row["office_mcp_alias"]: (row["method"], row["path"])
        for row in rows
        if row["office_mcp_alias"]
    }
    assert aliases == {key: (op["method"], op["path"]) for key, op in _catalog()["aliases"].items()}


def test_updated_crm_contracts():
    pilot = "/api/v1/office/crm/journey-pilot"
    assert local_route("GET", pilot)["alias"] == "v1.crm.pilot_status"
    assert local_route("POST", pilot)["alias"] == "v1.crm.pilot_decision"
    assert any(
        param["name"] == "request_id" for param in native.definition("GET", pilot)["parameters"]
    )
    decision = native.definition("POST", pilot)["requestBody"]["content"]["application/json"][
        "schema"
    ]
    model = decision["$ref"].split("/")[-1]
    assert {"service_id", "service_version", "service_policy_checked"} <= native.catalog()[
        "schemas"
    ][model]["properties"].keys()
    for tool in ("consultar_funil_crm", "exportar_funil_crm"):
        schema = local_tool(tool)["inputSchema"]
        lookup = schema["properties"]["consulta"]["$ref"].split("/")[-1]
        assert {"board_view", "with_activities", "offset", "limit"} <= schema["$defs"][lookup][
            "properties"
        ].keys()


def test_api_reference_names_stable_even_with_duplicates_and_cycles(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if not (scripts / "generate_api.py").is_file():
        pytest.skip("A geração de contratos requer a árvore de desenvolvimento do SaaS.")
    monkeypatch.syspath_prepend(str(scripts))
    from generate_api import stable_models

    prefix = "#/components/schemas/"

    def build(left, right):
        models = {
            left: {"name": "A", "properties": {"child": {"$ref": prefix + left}}},
            right: {"name": "B"},
        }
        ops = {"POST /b": {"$ref": prefix + right}, "GET /a": {"$ref": prefix + left}}
        return stable_models(ops, models)

    a = build("Lookup", "other__Lookup")
    b = build("module__Lookup", "Lookup")
    assert a == b
    commands, models = a
    assert len(models) == 2
    assert models["Lookup"]["properties"]["child"] == commands["GET /a"]
    assert models[commands["POST /b"]["$ref"].removeprefix(prefix)]["name"] == "B"


def test_reference_mapping_uses_discriminated_variant(monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    if not (scripts / "generate_api.py").is_file():
        pytest.skip("A geração de contratos requer a árvore de desenvolvimento do SaaS.")
    monkeypatch.syspath_prepend(str(scripts))
    from generate_api import stable_models

    prefix = "#/components/schemas/"
    ops = {
        "oneOf": [{"$ref": prefix + "Create"}],
        "discriminator": {
            "propertyName": "action",
            "mapping": {"create": prefix + "other__Create"},
        },
    }
    models = {"Create": {"properties": {"action": {"const": "create"}}}}
    result, _ = stable_models(ops, models)
    assert result["discriminator"]["mapping"]["create"] == result["oneOf"][0]["$ref"]


def test_documented_api_difference_is_measured():
    docs = Path(__file__).resolve().parents[1] / "docs"
    if not (docs / "paridade.csv").exists():
        pytest.skip("O inventário faz parte do repositório.")
    api = set(native.catalog()["operations"])
    aliases = {s["method"] + " " + s["path"] for s in _catalog()["aliases"].values()}
    assert len(api - aliases) == 119
    assert (
        f"Existem {len(api - aliases)} pares da API do CLI sem um alias direto"
        in (docs / "paridade.md").read_text()
    )

"""Contrats d'API (contract-first) : lisibles, versionnés en /v1 et déclarant leur sécurité.

Ce test ne lance aucun service. La conformité des réponses réelles au contrat est vérifiée par
tests/e2e/test_dashboard_contract.py sur la plateforme qui tourne.
"""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OPENAPI = sorted((ROOT / "contracts" / "openapi").glob("*.yaml"))
METHODS = {"get", "post", "put", "patch", "delete"}


def test_les_contrats_sont_presents():
    names = {p.name for p in OPENAPI}
    assert {"orders.v1.yaml", "stock.v1.yaml", "payment.v1.yaml", "auth.v1.yaml", "dashboard.v1.yaml"} <= names
    assert (ROOT / "contracts" / "graphql" / "catalog.graphql").exists()


@pytest.mark.parametrize("path", OPENAPI, ids=lambda p: p.name)
def test_contrat_openapi(path):
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert spec["openapi"].startswith("3.")
    assert spec["info"]["version"]
    # Versionnement : chaque route commence par /v1/
    for route in spec["paths"]:
        assert route.startswith("/v1/"), f"{path.name} : {route} n'est pas versionnée"
    # Sécurité déclarée : un schéma bearerAuth, et chaque opération est protégée ou explicitement publique
    assert "bearerAuth" in spec["components"]["securitySchemes"]
    default = spec.get("security")
    for route, item in spec["paths"].items():
        for method, op in item.items():
            if method in METHODS:
                security = op.get("security", default)
                assert security is not None, f"{path.name} : {method.upper()} {route} sans sécurité déclarée"
    # Les références internes pointent vers des composants qui existent
    text = path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "$ref: '#/components/" in line:
            ref = line.split("$ref: '#/components/")[1].split("'")[0]
            kind, name = ref.split("/")
            assert name in spec["components"].get(kind, {}), f"{path.name} : référence cassée {ref}"


def test_schema_graphql_declare_les_mutations_du_crud():
    sdl = (ROOT / "contracts" / "graphql" / "catalog.graphql").read_text(encoding="utf-8")
    assert "type Mutation" in sdl
    for word in ("createProduct", "updateProduct"):
        assert word in sdl

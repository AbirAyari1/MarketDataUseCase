"""Jeton expiré (401) et conformité de l'API Dashboard à son contrat, sur la plateforme qui tourne.

Aucune écriture : uniquement des lectures. Le jeton expiré est signé avec JWT_SECRET du .env, comme le ferait le
service Auth, mais avec une date d'expiration passée.
Lancer : .venv\\Scripts\\python -m pytest tests\\e2e\\test_auth_expiry_and_contract.py -v
"""
import os
import time
from pathlib import Path

import httpx
import jsonschema
import jwt
import pytest
import yaml
from dotenv import load_dotenv
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

GATEWAY = "http://127.0.0.1:8090/api"
INVENTORY = "http://127.0.0.1:8002"


def login(email_env: str, default: str | None = None) -> dict:
    email = os.environ.get(email_env, default)
    assert email, f"{email_env} absent du .env"
    r = httpx.post(f"{GATEWAY}/v1/auth/login", json={"email": email, "password": os.environ["DEMO_PASSWORD"]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def expired_token(roles: list[str]) -> str:
    now = int(time.time())
    claims = {"iss": "made-in-tunisia-auth", "sub": "1", "roles": roles, "typ": "access", "iat": now - 1000, "exp": now - 100}
    return jwt.encode(claims, os.environ["JWT_SECRET"], algorithm="HS256")


# ------------------------------------------------------------------ jeton expiré
def test_jeton_expire_refuse_a_la_gateway():
    r = httpx.get(f"{GATEWAY}/v1/warehouses", headers={"Authorization": f"Bearer {expired_token(['admin'])}"})
    assert r.status_code == 401
    assert r.json()["code"] == "UNAUTHENTICATED"


def test_jeton_expire_refuse_aussi_par_le_service_appele_directement():
    """Défense en profondeur : sans passer par la gateway, le service refuse lui-même le jeton expiré."""
    r = httpx.get(f"{INVENTORY}/v1/warehouses", headers={"Authorization": f"Bearer {expired_token(['admin'])}"})
    assert r.status_code == 401
    assert "expiré" in r.text


# ------------------------------------------------------------------ contrat dashboard.v1.yaml
SPEC = yaml.safe_load((ROOT / "contracts" / "openapi" / "dashboard.v1.yaml").read_text(encoding="utf-8"))
REGISTRY = Registry().with_resource("urn:dashboard", Resource.from_contents(SPEC, default_specification=DRAFT202012))
GET_PATHS = [p for p, item in SPEC["paths"].items() if "get" in item]


def _absolute(node):
    """Réécrit les références '#/components/…' vers le document du contrat enregistré sous urn:dashboard."""
    if isinstance(node, dict):
        return {k: ("urn:dashboard" + v if k == "$ref" and v.startswith("#/") else _absolute(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_absolute(x) for x in node]
    return node


@pytest.fixture(scope="module")
def admin():
    return login("TEST_ADMIN_EMAIL")


@pytest.mark.parametrize("path", GET_PATHS)
def test_reponse_conforme_au_contrat(path, admin):
    r = httpx.get(f"{GATEWAY}{path}", headers=admin, timeout=20)
    assert r.status_code == 200, r.text
    schema = _absolute(SPEC["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"])
    errors = [f"{list(e.absolute_path)}: {e.message}" for e in jsonschema.Draft202012Validator(schema, registry=REGISTRY).iter_errors(r.json())]
    assert not errors, errors[:5]


def test_matrice_des_droits_du_contrat():
    """dashboard.v1.yaml : catalog_manager n'a pas accès aux entrepôts (403), service_account pas au tableau de bord."""
    assert httpx.get(f"{GATEWAY}/v1/logistics/warehouses", headers=login("TEST_CATALOG_EMAIL", "catalogue@madeintunisia.tn")).status_code == 403
    assert httpx.get(f"{GATEWAY}/v1/dashboard/summary").status_code == 401

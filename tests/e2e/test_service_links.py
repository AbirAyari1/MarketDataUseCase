"""Liens entre services sans clé étrangère (ADR-006) : product_id et order_id vérifiés par le code.

- Seul le service Commandes (propriétaire des order_id) réserve, rend ou confirme du stock et crée un paiement.
- Stock vérifie un product_id auprès de l'API Catalogue, sauf quand l'appelant est le Catalogue lui-même.
- Stock répond 404 (et non 409 « rupture ») pour un produit qu'il ne connaît pas.

Aucun test n'écrit de donnée : chaque appel est refusé avant toute écriture.
Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import base64
import json
import os

import httpx
import pytest

from test_platform import GATEWAY, admin, analyst  # noqa: F401 (fixtures)

STOCK = "http://127.0.0.1:8002/v1"
PAYMENT = "http://127.0.0.1:8003/v1"
ORDERS = "http://127.0.0.1:8001/v1"
UNKNOWN_ORDER = 999_999_999
UNKNOWN_PRODUCT = 999_999


def service_token(api_key_env: str) -> dict:
    r = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": os.environ[api_key_env]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def claims(headers: dict) -> dict:
    payload = headers["Authorization"].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


@pytest.fixture(scope="module")
def catalog_svc() -> dict:
    return service_token("CATALOG_SVC_API_KEY")


@pytest.fixture(scope="module")
def dashboard_svc() -> dict:
    return service_token("DASHBOARD_SVC_API_KEY")


# ---------------------------------------------------------------- identité des comptes techniques
def test_service_token_names_its_account(catalog_svc):
    assert claims(catalog_svc)["svc"] == "catalog-svc"


def test_person_token_has_no_service_name(admin):
    assert "svc" not in claims(admin)


# ---------------------------------------------------------------- order_id : seul le service Commandes agit
@pytest.mark.parametrize("path", ["/stock/reserve", "/stock/release", "/stock/commit"])
def test_other_service_cannot_touch_an_order_stock(catalog_svc, dashboard_svc, path):
    body = {"order_id": UNKNOWN_ORDER}
    if path == "/stock/reserve":
        body["items"] = [{"product_id": 1, "quantity": 1}]
    for headers in (catalog_svc, dashboard_svc):
        r = httpx.post(f"{STOCK}{path}", headers=headers, json=body)
        assert r.status_code == 403, r.text


def test_other_service_cannot_create_a_payment(catalog_svc, dashboard_svc):
    for headers in (catalog_svc, dashboard_svc):
        r = httpx.post(
            f"{PAYMENT}/payments",
            headers={**headers, "Idempotency-Key": "00000000-0000-4000-8000-000000000001"},
            json={"order_id": UNKNOWN_ORDER, "amount_cents": 100, "currency": "EUR"},
        )
        assert r.status_code == 403, r.text


def test_staff_role_cannot_create_a_payment(analyst):
    r = httpx.post(
        f"{PAYMENT}/payments",
        headers={**analyst, "Idempotency-Key": "00000000-0000-4000-8000-000000000002"},
        json={"order_id": UNKNOWN_ORDER, "amount_cents": 100, "currency": "EUR"},
    )
    assert r.status_code == 403


def test_purchases_export_is_for_recommendations_only(catalog_svc):
    assert httpx.get(f"{ORDERS}/purchases/snapshot", headers=catalog_svc).status_code == 403


# ---------------------------------------------------------------- product_id : vérifié auprès du Catalogue
def test_stock_for_unknown_product_is_refused(admin):
    r = httpx.post(f"{GATEWAY}/stock", headers=admin, json={"product_id": UNKNOWN_PRODUCT, "warehouse_id": 1, "quantity": 5})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == "PRODUCT_NOT_FOUND"


def test_catalog_is_trusted_for_its_own_product_ids(catalog_svc):
    """Le Catalogue, propriétaire des product_id, n'est pas revérifié : la requête va jusqu'au contrôle de l'entrepôt
    (entrepôt inexistant → 404 sur l'entrepôt, pas sur le produit). Rien n'est écrit."""
    r = httpx.post(f"{STOCK}/stock", headers=catalog_svc, json={"product_id": UNKNOWN_PRODUCT, "warehouse_id": 999, "quantity": 5})
    assert r.status_code == 404, r.text
    assert r.json()["code"] != "PRODUCT_NOT_FOUND"
    assert "Entrepôt" in r.json()["message"]


def test_reserving_an_unknown_product_is_404_not_409(admin):
    r = httpx.post(f"{GATEWAY}/stock/reserve", headers=admin,
                   json={"order_id": UNKNOWN_ORDER, "items": [{"product_id": UNKNOWN_PRODUCT, "quantity": 1}]})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == "PRODUCT_NOT_FOUND"

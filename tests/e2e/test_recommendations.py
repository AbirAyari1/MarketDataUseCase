"""Tests de bout en bout du service Recommandations (bonus Neo4j, ADR-008), sur la plateforme qui tourne.

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import os
import time

import httpx
import pytest

from test_platform import GATEWAY, admin, analyst, catalog, customer_id, order  # noqa: F401 (fixtures)

RECO = "http://127.0.0.1:8007/v1/recommendations"


def status(headers) -> dict:
    r = httpx.get(f"{GATEWAY}/recommendations/status", headers=headers, timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- lecture publique
def test_anonymous_reads_recommendations_through_gateway(catalog):
    product_id = catalog[0]["productId"]
    r = httpx.get(f"{GATEWAY}/recommendations/products/{product_id}", params={"limit": 5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["product_id"] == product_id and body["algorithm"] == "cosine_time_decay"
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= s <= 1 for s in scores)
    assert all(i["product_id"] != product_id for i in body["items"])  # jamais le produit lui-même
    assert all(i["orders_together"] >= body["min_orders_together"] for i in body["items"])
    assert len(body["items"]) <= 5


def test_unknown_product_has_no_recommendation():
    r = httpx.get(f"{GATEWAY}/recommendations/products/999999")
    assert r.status_code == 200 and r.json()["items"] == []


def test_invalid_limit_is_400():
    r = httpx.get(f"{RECO}/products/1", params={"limit": 500})
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------- sécurité
def test_public_route_is_read_only_at_gateway():
    r = httpx.post(f"{GATEWAY}/recommendations/products/1")
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"


def test_invalid_token_is_refused_even_on_public_route():
    r = httpx.get(f"{GATEWAY}/recommendations/products/1", headers={"Authorization": "Bearer faux"})
    assert r.status_code == 401


def test_status_requires_token():
    assert httpx.get(f"{GATEWAY}/recommendations/status").status_code == 401


def test_analyst_reads_status_but_cannot_rebuild(analyst):
    assert status(analyst)["products"] > 0
    assert httpx.post(f"{GATEWAY}/recommendations/rebuild", headers=analyst).status_code == 403


# ---------------------------------------------------------------- flux Kafka → graphe
def test_paid_order_reaches_graph_through_kafka(admin, catalog, customer_id):
    """Une commande payée (Saga) est publiée dans order-events puis comptée une fois dans Neo4j."""
    cheap = [p for p in sorted(catalog, key=lambda p: p["priceCents"]) if (p["availableStock"] or 0) >= 1][:2]
    if len(cheap) < 2:
        pytest.skip("pas deux produits en stock")
    before = status(admin)["orders_streamed"]
    r = order(admin, customer_id, [{"product_id": p["productId"], "quantity": 1} for p in cheap])
    assert r.status_code == 201 and r.json()["status"] == "paid", r.text
    started = time.monotonic()
    while time.monotonic() - started < 15:
        if status(admin)["orders_streamed"] >= before + 1:
            break
        time.sleep(0.5)
    else:
        pytest.fail("commande payée absente du graphe après 15 s (voir reco_consumer_lag)")
    print(f"délai commande payée -> graphe : {time.monotonic() - started:.1f} s")


# ---------------------------------------------------------------- achats lus par l'API Commandes, pas par sa base
ORDERS_SNAPSHOT = "http://127.0.0.1:8001/v1/purchases/snapshot"


def service_token(api_key_env: str) -> dict:
    r = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": os.environ[api_key_env]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_purchases_snapshot_is_service_to_service_only(admin, analyst):
    """Export des achats : compte technique seulement, et jamais exposé par la gateway."""
    assert httpx.get(ORDERS_SNAPSHOT).status_code == 401
    assert httpx.get(ORDERS_SNAPSHOT, headers=admin).status_code == 403
    assert httpx.get(ORDERS_SNAPSHOT, headers=analyst).status_code == 403
    assert httpx.get(f"{GATEWAY}/purchases/snapshot", headers=admin).status_code == 404


def test_purchases_snapshot_has_no_personal_data():
    """Minimisation RGPD : ni client ni montant, seulement les produits de chaque commande achetée."""
    r = httpx.get(ORDERS_SNAPSHOT, headers=service_token("RECO_SVC_API_KEY"), timeout=60)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"snapshot_at", "orders", "purchases"}
    assert body["orders"] == len(body["purchases"]) > 0
    order_id, created_epoch, product_ids = body["purchases"][0]
    assert isinstance(order_id, int) and isinstance(created_epoch, float)
    assert product_ids == sorted(set(product_ids)) and all(isinstance(p, int) for p in product_ids)


def test_rebuild_reads_orders_through_api(admin):
    """Chargement complet par l'API Commandes (le rôle PostgreSQL reco_reader n'existe plus)."""
    r = httpx.post(f"{GATEWAY}/recommendations/rebuild", headers=admin, timeout=120)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["orders"] > 0 and body["products"] > 0 and body["pairs"] > 0
    assert status(admin)["snapshot_at"].startswith(body["snapshot_at"][:19])

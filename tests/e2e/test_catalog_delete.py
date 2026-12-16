"""Suppression d'un produit (CRUD GraphQL du catalogue, ADR-002) : déjà commandé → archivé, jamais supprimé.

Le Catalogue demande au service Commandes si le produit a été commandé (API interne, jamais sa base), puis fait
supprimer le stock par l'API Stock. Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import os

import httpx
import pymongo
import pytest

from test_platform import GATEWAY, admin, analyst  # noqa: F401 (fixtures)

GRAPHQL = f"{GATEWAY}/graphql"
ORDERS = "http://127.0.0.1:8001/v1"
STOCK = "http://127.0.0.1:8002/v1"

DELETE = "mutation($id: Int!) { deleteProduct(productId: $id) { productId outcome orderLines message } }"
PRODUCT = "query($id: Int!) { product(productId: $id) { productId status } }"


def gql(headers, query, **variables) -> dict:
    r = httpx.post(GRAPHQL, headers=headers, json={"query": query, "variables": variables}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def service_token(api_key_env: str) -> dict:
    r = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": os.environ[api_key_env]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_analyst_cannot_delete(analyst):
    body = gql(analyst, DELETE, id=1)
    assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"


def test_unknown_product_is_not_found(admin):
    body = gql(admin, DELETE, id=999_999)
    assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"


def test_ordered_product_is_archived_not_deleted(admin):
    """Un produit déjà commandé reste dans le catalogue, archivé. Le test le remet ensuite en vente."""
    catalog_svc = service_token("CATALOG_SVC_API_KEY")
    ordered = next(pid for pid in range(1, 63)
                   if httpx.get(f"{ORDERS}/products/{pid}/usage", headers=catalog_svc).json().get("ordered"))
    try:
        result = gql(admin, DELETE, id=ordered)["data"]["deleteProduct"]
        assert result["outcome"] == "ARCHIVED" and result["orderLines"] > 0, result
        assert gql(admin, PRODUCT, id=ordered)["data"]["product"]["status"] == "INACTIVE"
        assert httpx.get(f"{GATEWAY}/stock/{ordered}", headers=admin).status_code == 200  # stock conservé
    finally:
        # Pas de mutation de réactivation dans le contrat : remise en vente directe, pour ne pas fausser la boutique.
        pymongo.MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"))[os.environ["MONGO_DATABASE"]]["catalog"] \
            .update_one({"product_id": ordered}, {"$set": {"status": "active"}})


def test_never_ordered_product_is_deleted_with_its_stock(admin):
    create = gql(admin, """mutation { createProduct(input: {name: "Produit de test (suppression)", category: "Décoration",
                 priceCents: 990, warehouseId: 1, initialStock: 2, attributes: {matiere: "test"}}) { productId } }""")
    pid = create["data"]["createProduct"]["productId"]
    assert httpx.get(f"{GATEWAY}/stock/{pid}", headers=admin).json()["available"] == 2

    result = gql(admin, DELETE, id=pid)["data"]["deleteProduct"]
    assert result == {"productId": pid, "outcome": "DELETED", "orderLines": 0, "message": result["message"]}
    assert gql(admin, PRODUCT, id=pid)["data"]["product"] is None
    assert httpx.get(f"{GATEWAY}/stock/{pid}", headers=admin).status_code == 404


def test_internal_routes_are_for_the_catalog_only(admin):
    reco = service_token("RECO_SVC_API_KEY")
    assert httpx.get(f"{ORDERS}/products/1/usage", headers=reco).status_code == 403
    assert httpx.get(f"{ORDERS}/products/1/usage", headers=admin).status_code == 403
    assert httpx.get(f"{GATEWAY}/products/1/usage", headers=admin).status_code == 404  # absente de la gateway
    assert httpx.delete(f"{STOCK}/stock/999999", headers=admin).status_code == 403


def test_stock_of_a_reserved_product_cannot_be_deleted(admin):
    """Garde-fou côté Stock, même si le Catalogue se trompait : réservations → 409, rien n'est supprimé.
    Produit pris dans la dernière commande payée par la Saga : il a forcément une réservation (les commandes
    importées avant la Saga n'en ont pas, leur stock ne doit pas servir à ce test)."""
    catalog_svc = service_token("CATALOG_SVC_API_KEY")
    latest = httpx.get(f"{GATEWAY}/orders", headers=admin, params={"status": "paid", "limit": 1}).json()["items"][0]
    ordered = httpx.get(f"{GATEWAY}/orders/{latest['id']}", headers=admin).json()["items"][0]["product_id"]
    r = httpx.delete(f"{STOCK}/stock/{ordered}", headers=catalog_svc)
    if r.status_code == 200:
        pytest.fail(f"stock du produit {ordered} supprimé alors qu'il est commandé : {r.text}")
    assert r.status_code == 409 and r.json()["code"] == "PRODUCT_HAS_RESERVATIONS"

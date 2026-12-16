"""Tests de bout en bout sur la plateforme qui tourne (start-all.ps1).

Aucune donnée en dur : les comptes de test viennent de .env et les produits, prix, stocks et clients
sont lus dans les bases via les API avant chaque scénario.

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import os
import uuid

import httpx
import pytest
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))

AUTH, ORDERS, STOCK, CATALOG = (f"http://127.0.0.1:{p}" for p in (8005, 8001, 8002, 8004))
GATEWAY = "http://127.0.0.1:8090/api/v1"


def login(email_env: str) -> dict:
    response = httpx.post(f"{AUTH}/v1/auth/login", json={"email": os.environ[email_env], "password": os.environ["DEMO_PASSWORD"]})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope="module")
def admin():
    return login("TEST_ADMIN_EMAIL")


@pytest.fixture(scope="module")
def analyst():
    return login("TEST_ANALYST_EMAIL")


@pytest.fixture(scope="module")
def catalog(analyst) -> list[dict]:
    """Produits actifs avec leur stock disponible, tels qu'ils sont en base."""
    query = "{ products(limit: 100) { items { productId name priceCents attributes availableStock } } }"
    items = httpx.post(f"{CATALOG}/v1/graphql", headers=analyst, json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    assert items, "catalogue vide"
    return items


@pytest.fixture(scope="module")
def customer_id(admin) -> int:
    return httpx.get(f"{ORDERS}/v1/customers", headers=admin, params={"limit": 1}).json()["items"][0]["id"]


COMFORT_STOCK = 5  # marge pour ne pas vider les pièces rares d'un test à l'autre


def refresh_stock(catalog) -> None:
    """Relit le stock disponible : les scénarios précédents en ont consommé une partie."""
    query = "{ products(limit: 100) { items { productId availableStock } } }"
    items = httpx.post(f"{CATALOG}/v1/graphql", headers=login("TEST_ANALYST_EMAIL"), json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    live = {p["productId"]: p["availableStock"] for p in items}
    for p in catalog:
        p["availableStock"] = live.get(p["productId"], 0)


def pick(catalog, *, max_price=None, min_price=None, min_stock=1):
    refresh_stock(catalog)
    candidates = [
        p for p in sorted(catalog, key=lambda p: p["priceCents"])
        if (max_price is None or p["priceCents"] <= max_price)
        and (min_price is None or p["priceCents"] > min_price)
    ]
    # D'abord un produit bien approvisionné, sinon le premier qui suffit au scénario.
    for floor in (max(min_stock, COMFORT_STOCK), min_stock):
        for p in candidates:
            if (p["availableStock"] or 0) >= floor:
                return p
    pytest.skip("aucun produit en base ne correspond au scénario")


def available(headers, product_id: int) -> int:
    return httpx.get(f"{STOCK}/v1/stock/{product_id}", headers=headers).json()["available"]


def order(headers, customer_id, items, key=None, card_number=None):
    body = {"customer_id": customer_id, "items": items}
    if card_number:  # numéro de carte de test (ADR-012) ; sans lui (compte admin), paiement accepté
        body["card_number"] = card_number
    return httpx.post(
        f"{ORDERS}/v1/orders",
        headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())},
        json=body,
        timeout=10,
    )


# ---------------------------------------------------------------- sécurité
def test_without_token_is_401():
    assert httpx.get(f"{ORDERS}/v1/orders").status_code == 401


def test_bad_token_is_401():
    assert httpx.get(f"{ORDERS}/v1/orders", headers={"Authorization": "Bearer abc"}).status_code == 401


def test_wrong_password_is_401():
    r = httpx.post(f"{AUTH}/v1/auth/login", json={"email": os.environ["TEST_ADMIN_EMAIL"], "password": "mauvais-mot-de-passe"})
    assert r.status_code == 401


def test_analyst_cannot_create_order(analyst, catalog, customer_id):
    assert order(analyst, customer_id, [{"product_id": catalog[0]["productId"], "quantity": 1}]).status_code == 403


def test_analyst_can_read_orders(analyst):
    assert httpx.get(f"{ORDERS}/v1/orders", headers=analyst).status_code == 200


def test_analyst_cannot_list_customers(analyst):
    assert httpx.get(f"{ORDERS}/v1/customers", headers=analyst).status_code == 403


def test_customers_never_expose_email(admin):
    page = httpx.get(f"{ORDERS}/v1/customers", headers=admin, params={"limit": 5}).json()
    assert page["total"] > 0 and all("email" not in c for c in page["items"])


def test_graphql_mutation_forbidden_for_analyst(analyst, catalog):
    pid = catalog[0]["productId"]
    r = httpx.post(f"{CATALOG}/v1/graphql", headers=analyst, json={"query": f"mutation {{ archiveProduct(productId: {pid}) {{ name }} }}"})
    assert r.json()["errors"][0]["extensions"]["code"] == "FORBIDDEN"


def test_graphql_mutation_without_token_is_unauthenticated(catalog):
    pid = catalog[0]["productId"]
    r = httpx.post(f"{CATALOG}/v1/graphql", json={"query": f"mutation {{ archiveProduct(productId: {pid}) {{ name }} }}"})
    assert r.json()["errors"][0]["extensions"]["code"] == "UNAUTHENTICATED"


# ---------------------------------------------------------------- catalogue / stock
def test_graphql_returns_only_requested_fields(analyst, catalog):
    pid = catalog[0]["productId"]
    r = httpx.post(f"{CATALOG}/v1/graphql", headers=analyst, json={"query": f"{{ product(productId: {pid}) {{ name attributes }} }}"})
    assert set(r.json()["data"]["product"]) == {"name", "attributes"}


def test_warehouse_status_follows_fill_rate(analyst):
    warehouses = httpx.get(f"{STOCK}/v1/warehouses", headers=analyst).json()
    assert warehouses
    for w in warehouses:
        assert w["fill_rate"] == pytest.approx(100 * w["used_units"] / w["capacity_units"], abs=0.1)
        assert w["status"] == ("near_saturation" if w["fill_rate"] > 90 else "normal")


# ---------------------------------------------------------------- commandes / Saga
def test_paid_order_removes_stock(admin, catalog, customer_id):
    product = pick(catalog, min_stock=2)
    before = available(admin, product["productId"])
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 2}])
    assert r.status_code == 201
    assert r.json()["status"] == "paid"
    assert r.json()["total_cents"] == 2 * product["priceCents"]  # prix relu dans le catalogue
    assert available(admin, product["productId"]) == before - 2


def test_same_idempotency_key_reserves_once(admin, catalog, customer_id):
    product = pick(catalog, min_stock=1)
    key = str(uuid.uuid4())
    before = available(admin, product["productId"])
    first = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], key=key)
    second = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], key=key)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert available(admin, product["productId"]) == before - 1


def test_payment_failure_releases_stock(admin, catalog, customer_id):
    """Carte refusée (fonds insuffisants) : paiement failed, réservation rendue (compensation Saga). ADR-012."""
    product = pick(catalog, min_stock=1)
    before = available(admin, product["productId"])
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], card_number="4000000000009995")
    assert r.status_code == 201
    assert r.json()["status"] == "payment_failed"
    assert r.json()["failure_reason"] == "CARD_DECLINED_INSUFFICIENT_FUNDS"
    assert available(admin, product["productId"]) == before  # compensation Saga


def test_stolen_card_is_refused(admin, catalog, customer_id):
    product = pick(catalog, min_stock=1)
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], card_number="4000000000009979")
    assert r.status_code == 201 and r.json()["status"] == "payment_failed"
    assert r.json()["failure_reason"] == "CARD_REPORTED_STOLEN"


def test_large_order_is_paid_with_a_valid_card(admin, catalog, customer_id):
    """Le montant ne décide plus du refus : une commande de plus de 200 € passe avec une carte valide."""
    feasible = [(p, 20000 // p["priceCents"] + 1) for p in catalog
                if p["priceCents"] > 0 and (p["availableStock"] or 0) >= 20000 // p["priceCents"] + 1]
    if not feasible:
        pytest.skip("aucun produit n'a assez de stock pour une commande de plus de 200 €")
    product, quantity = max(feasible, key=lambda pq: pq[0]["priceCents"])
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": quantity}])
    assert r.status_code == 201, r.text
    assert r.json()["total_cents"] > 20000 and r.json()["status"] == "paid"


def test_mistyped_card_number_is_400(admin, catalog, customer_id):
    """Clé de Luhn fausse (faute de frappe) : refusée avant la banque, sans créer de commande."""
    r = order(admin, customer_id, [{"product_id": catalog[0]["productId"], "quantity": 1}], card_number="4242424242424241")
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"
    assert "4242424242424241" not in r.text  # le numéro n'est jamais renvoyé, même dans une erreur


def test_unknown_card_is_refused(admin, catalog, customer_id):
    """Numéro valide mais absent des cartes de test : refusé comme par un prestataire en mode test."""
    product = pick(catalog, min_stock=1)
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], card_number="5555555555554444")
    assert r.status_code == 201 and r.json()["status"] == "payment_failed"
    assert r.json()["failure_reason"] == "CARD_UNKNOWN"


def test_insufficient_stock_is_409(admin, catalog, customer_id):
    product = min((p for p in catalog if (p["availableStock"] or 0) < 99), key=lambda p: p["availableStock"] or 0)
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": (product["availableStock"] or 0) + 1}])
    assert r.status_code == 409
    assert r.json()["code"] == "INSUFFICIENT_STOCK"


def test_unknown_product_is_404(admin, catalog, customer_id):
    unknown = max(p["productId"] for p in catalog) + 10_000
    assert order(admin, customer_id, [{"product_id": unknown, "quantity": 1}]).status_code == 404


# ---------------------------------------------------------------- gateway + tableau de bord
def test_gateway_rejects_missing_token_with_json_error():
    r = httpx.get(f"{GATEWAY}/orders")
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"


def test_dashboard_numbers_come_from_streaming(analyst):
    summary = httpx.get(f"{GATEWAY}/dashboard/summary", headers=analyst).json()
    assert summary["source"].startswith("spark-streaming")
    assert summary["orders"] >= summary["orders_paid"] + summary["orders_failed"] - 1


def test_dashboard_summary_compares_with_a_previous_day(analyst):
    """Tendances : même période (minuit → même heure) un jour précédent, jamais aujourd'hui."""
    compare = httpx.get(f"{GATEWAY}/dashboard/summary", headers=analyst).json()["compare"]
    if compare is None:
        pytest.skip("aucun jour d'activité dans les 30 derniers jours")
    from datetime import date  # noqa: PLC0415

    assert date.fromisoformat(compare["date"]) < date.today()
    assert compare["orders"] >= compare["orders_paid"] + compare["orders_failed"] - 1
    for key in ("revenue_cents", "average_basket_cents", "payment_failure_rate", "until", "is_yesterday"):
        assert key in compare


def test_low_stock_lists_latest_movement_first(analyst):
    """Un produit qui vient de s'épuiser est en tête de « Stock à surveiller », pas noyé dans la liste."""
    from datetime import datetime  # noqa: PLC0415

    lines = httpx.get(f"{GATEWAY}/dashboard/low-stock", headers=analyst).json()
    moments = [datetime.fromisoformat(l["updated_at"]) for l in lines]
    assert moments == sorted(moments, reverse=True)


def test_alerts_carry_the_product_name(analyst):
    """Les alertes sur un produit affichent son nom (lu dans le Catalogue), le numéro reste entre parenthèses."""
    items = httpx.get(f"{GATEWAY}/alerts", params={"type": "low_stock", "limit": 20}, headers=analyst).json()["items"]
    if not items:
        pytest.skip("aucune alerte de stock")
    named = [a for a in items if a["product_name"]]
    assert named, "aucun nom de produit trouvé dans le Catalogue"
    for a in named:
        assert a["product_name"] in a["title"] and f"(n° {a['details']['product_id']})" in a["title"]


def test_platform_kpis_read_prometheus(analyst):
    k = httpx.get(f"{GATEWAY}/platform/kpis", headers=analyst).json()
    if not k["available"]:
        pytest.skip("Prometheus arrêté")
    assert k["api_latency_p95_ms"] is None or k["api_latency_p95_ms"] >= 0
    assert 0 <= k["api_error_rate_pct"] <= 100
    assert set(k["kafka_by_topic"]) == {"order-events", "clickstream-events", "stock-events"}
    assert k["objectives"] == {"latency_p95_ms": 500, "error_rate_pct": 1, "kafka_lag": 1000}


def test_gateway_rejects_internal_route_without_token():
    """Utilisateurs internes : sans jeton valide, la gateway répond 401 (le catalogue est la seule exception)."""
    for path in ("/dashboard/summary", "/stock", "/customers", "/auth/me"):
        assert httpx.get(f"{GATEWAY}{path}").status_code == 401, path


# ---------------------------------------------------------------- rôle customer (boutique)
def register(email: str | None = None, via_gateway: bool = False) -> tuple[dict, str]:
    """Compte client jetable : email aléatoire sur un domaine réservé aux tests (.test, RFC 2606)."""
    email = email or f"e2e-{uuid.uuid4().hex[:12]}@clients.test"
    url = f"{GATEWAY}/auth/register" if via_gateway else f"{AUTH}/v1/auth/register"
    r = httpx.post(url, json={"email": email, "password": os.environ["DEMO_PASSWORD"] + "-client"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, email


def with_profile(headers: dict, name: str) -> int:
    r = httpx.put(f"{GATEWAY}/customers/me", headers=headers, json={"name": name, "city": "Sousse", "country": "TN"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


@pytest.fixture(scope="module")
def shopper() -> dict:
    headers, _ = register(via_gateway=True)
    return {"headers": headers, "customer_id": with_profile(headers, "Client e2e A")}


@pytest.fixture(scope="module")
def other_shopper() -> dict:
    headers, _ = register()
    return {"headers": headers, "customer_id": with_profile(headers, "Client e2e B")}


def gw_order(headers, items, customer_id=None, key=None, card_number="4242424242424242"):
    body = {"items": items} | ({"customer_id": customer_id} if customer_id else {}) | ({"card_number": card_number} if card_number else {})
    return httpx.post(f"{GATEWAY}/orders", headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())}, json=body, timeout=10)


def test_anonymous_visitor_reads_catalog_through_gateway():
    r = httpx.post(f"{GATEWAY}/graphql", json={"query": "{ products(limit: 5) { total items { name status priceCents } } }"})
    assert r.status_code == 200 and "errors" not in r.json()
    page = r.json()["data"]["products"]
    assert page["total"] > 0 and all(p["status"] == "ACTIVE" for p in page["items"])


def test_anonymous_cannot_see_archived_products():
    r = httpx.post(f"{GATEWAY}/graphql", json={"query": '{ products(filter: {status: INACTIVE}) { items { status } } }'})
    assert all(p["status"] == "ACTIVE" for p in r.json()["data"]["products"]["items"])


def test_product_photos_are_public_and_credited():
    """Photos hébergées dans S3, servies par le catalogue via une route publique ; crédit de licence présent."""
    r = httpx.post(f"{GATEWAY}/graphql", json={"query": "{ products(limit: 100) { items { imageUrl imageCredit { author license source } } } }"})
    with_photo = [p for p in r.json()["data"]["products"]["items"] if p["imageUrl"]]
    if not with_photo:
        pytest.skip("aucune photo importée (db/import_product_photos.py)")
    p = with_photo[0]
    assert p["imageCredit"] and p["imageCredit"]["license"] and p["imageCredit"]["source"].startswith("https://")
    photo = httpx.get(f"http://127.0.0.1:8090{p['imageUrl']}")  # sans jeton
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
    assert photo.content[:2] == b"\xff\xd8"
    assert httpx.get(f"{GATEWAY}/media/products/999999.jpg").json()["code"] == "NOT_FOUND"


def test_catalog_with_invalid_token_is_401_at_gateway():
    r = httpx.post(f"{GATEWAY}/graphql", headers={"Authorization": "Bearer faux"}, json={"query": "{ categories { name } }"})
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"


def test_anonymous_cannot_order_401():
    assert httpx.post(f"{GATEWAY}/orders", json={"items": [{"product_id": 1, "quantity": 1}]}).status_code == 401


def test_register_always_gives_customer_role(shopper):
    me = httpx.get(f"{GATEWAY}/auth/me", headers=shopper["headers"]).json()
    assert me["roles"] == ["customer"]


def test_register_ignores_role_injection():
    email = f"e2e-{uuid.uuid4().hex[:12]}@clients.test"
    r = httpx.post(f"{AUTH}/v1/auth/register", json={"email": email, "password": "Mot-de-passe-long-1", "roles": ["admin"]})
    assert r.status_code == 201
    token = r.json()["access_token"]
    assert httpx.get(f"{AUTH}/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["roles"] == ["customer"]


def test_customer_reads_catalog(shopper):
    r = httpx.post(f"{GATEWAY}/graphql", headers=shopper["headers"], json={"query": "{ categories { name productCount } }"})
    assert r.status_code == 200 and r.json()["data"]["categories"]


def test_customer_cannot_modify_catalog(shopper, catalog):
    pid = catalog[0]["productId"]
    r = httpx.post(f"{GATEWAY}/graphql", headers=shopper["headers"], json={"query": f"mutation {{ archiveProduct(productId: {pid}) {{ name }} }}"})
    assert r.json()["errors"][0]["extensions"]["code"] == "FORBIDDEN"


def test_customer_without_profile_must_complete_it(catalog):
    headers, _ = register()
    r = gw_order(headers, [{"product_id": catalog[0]["productId"], "quantity": 1}])
    assert r.status_code == 409 and r.json()["code"] == "PROFILE_REQUIRED"


def test_customer_creates_own_order(shopper, catalog):
    product = pick(catalog, min_stock=1)
    r = gw_order(shopper["headers"], [{"product_id": product["productId"], "quantity": 1}])
    assert r.status_code == 201, r.text
    assert r.json()["customer_id"] == shopper["customer_id"]  # déduit du jeton, pas du corps
    assert r.json()["status"] in ("paid", "payment_failed")


def test_customer_must_give_a_card_number(shopper, catalog):
    r = gw_order(shopper["headers"], [{"product_id": catalog[0]["productId"], "quantity": 1}], card_number=None)
    assert r.status_code == 400 and r.json()["code"] == "CARD_REQUIRED"


def test_customer_cannot_order_for_someone_else(shopper, other_shopper, catalog):
    r = gw_order(shopper["headers"], [{"product_id": catalog[0]["productId"], "quantity": 1}], customer_id=other_shopper["customer_id"])
    assert r.status_code == 403


def test_customer_sees_only_own_orders(shopper, other_shopper, catalog):
    product = pick(catalog, min_stock=1)
    other = gw_order(other_shopper["headers"], [{"product_id": product["productId"], "quantity": 1}])
    assert other.status_code == 201
    page = httpx.get(f"{GATEWAY}/orders", headers=shopper["headers"], params={"limit": 200}).json()
    assert page["total"] >= 1
    assert {o["customer_id"] for o in page["items"]} == {shopper["customer_id"]}
    # la commande d'un autre client « n'existe pas » pour lui : 404, sans révéler qu'elle existe
    assert httpx.get(f"{GATEWAY}/orders/{other.json()['id']}", headers=shopper["headers"]).status_code == 404


def test_customer_cannot_replay_another_customers_idempotency_key(shopper, other_shopper, catalog):
    product = pick(catalog, min_stock=1)
    key = str(uuid.uuid4())
    assert gw_order(other_shopper["headers"], [{"product_id": product["productId"], "quantity": 1}], key=key).status_code == 201
    r = gw_order(shopper["headers"], [{"product_id": product["productId"], "quantity": 1}], key=key)
    assert r.status_code == 409 and r.json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_customer_forbidden_on_internal_routes(shopper):
    h = shopper["headers"]
    assert httpx.get(f"{GATEWAY}/customers", headers=h).status_code == 403
    assert httpx.get(f"{GATEWAY}/dashboard/summary", headers=h).status_code == 403
    assert httpx.get(f"{GATEWAY}/stock", headers=h).status_code == 403
    assert httpx.patch(f"{GATEWAY}/orders/1/status", headers=h, json={"status": "preparing"}).status_code == 403


def test_customer_role_cannot_be_mixed_with_internal_role(admin):
    r = httpx.post(
        f"{AUTH}/v1/admin/users",
        headers=admin,
        json={"email": f"e2e-{uuid.uuid4().hex[:12]}@clients.test", "password": "Mot-de-passe-long-1", "roles": ["customer", "admin"]},
    )
    assert r.status_code == 400 and r.json()["code"] == "INVALID_ROLES"


def test_service_account_cannot_read_dashboard():
    key = os.environ["STOREFRONT_SVC_API_KEY"]
    token = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": key}).json()["access_token"]
    assert httpx.get(f"{GATEWAY}/dashboard/summary", headers={"Authorization": f"Bearer {token}"}).status_code == 403

"""Tests de bout en bout de l'outbox transactionnel (ADR-010) : ce que Kafka reçoit pour une commande.

Chaque test relit les topics depuis leur fin notée AVANT la commande : seuls les événements produits par le
scénario sont regardés. La panne de Kafka elle-même se montre avec scripts\\demo_outbox.py (elle arrête Kafka).

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import json
import time
import uuid

import httpx
import pytest
from confluent_kafka import Consumer, TopicPartition

from test_platform import admin, analyst, catalog, customer_id, order, pick  # noqa: F401 (fixtures)

KAFKA = "127.0.0.1:9092"


def _consumer() -> Consumer:
    return Consumer({"bootstrap.servers": KAFKA, "group.id": f"e2e-outbox-{uuid.uuid4()}", "enable.auto.commit": False})


def end_offsets(topic: str) -> dict[int, int]:
    c = _consumer()
    try:
        parts = c.list_topics(topic, timeout=10).topics[topic].partitions
        return {p: c.get_watermark_offsets(TopicPartition(topic, p), timeout=10)[1] for p in parts}
    finally:
        c.close()


def events_for(topic: str, offsets: dict[int, int], order_id: int, expected: int, timeout: float = 15) -> list[str]:
    """Types d'événements de la commande, dans l'ordre du topic, dès que `expected` sont arrivés (ou au délai)."""
    c = _consumer()
    c.assign([TopicPartition(topic, p, o) for p, o in offsets.items()])
    found: list[str] = []
    deadline = time.time() + timeout
    try:
        while time.time() < deadline and len(found) < expected:
            msg = c.poll(0.5)
            if msg is None or msg.error():
                continue
            event = json.loads(msg.value())
            if event.get("order_id") == order_id:
                found.append(event["event_type"])
        return found
    finally:
        c.close()


@pytest.fixture(scope="module", autouse=True)
def kafka_up():
    try:
        end_offsets("order-events")
    except Exception as exc:
        pytest.skip(f"Kafka indisponible : {exc}")


def test_paid_order_reaches_kafka_in_order(admin, catalog, customer_id):
    product = pick(catalog)
    orders_at, stock_at = end_offsets("order-events"), end_offsets("stock-events")
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}])
    assert r.status_code == 201 and r.json()["status"] == "paid", r.text
    order_id = r.json()["id"]
    assert events_for("order-events", orders_at, order_id, 2) == ["order_created", "order_paid"]
    stock = events_for("stock-events", stock_at, order_id, 2)
    assert stock[:1] == ["stock_reserved"] and "delivery_dispatched" in stock


def test_refused_payment_publishes_rollback(admin, catalog, customer_id):
    """Saga : paiement refusé → le stock rendu est visible dans Kafka (stock_reserved puis stock_released)."""
    product = pick(catalog, min_stock=1)
    orders_at, stock_at = end_offsets("order-events"), end_offsets("stock-events")
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], card_number="4000000000009995")
    assert r.json()["status"] == "payment_failed", r.text
    order_id = r.json()["id"]
    assert events_for("order-events", orders_at, order_id, 2) == ["order_created", "order_payment_failed"]
    stock = events_for("stock-events", stock_at, order_id, 2)
    assert stock[0] == "stock_reserved" and "stock_released" in stock and "delivery_dispatched" not in stock


def test_rolled_back_reservation_publishes_nothing(admin, catalog, customer_id):
    """Réservation refusée (stock insuffisant) : sa transaction est annulée, donc aucun événement de stock."""
    product = next((p for p in catalog if (p["availableStock"] or 0) < 100), None)  # quantité max par ligne : 100
    if product is None:
        pytest.skip("aucun produit avec moins de 100 pièces disponibles")
    stock_at = end_offsets("stock-events")
    orders_at = end_offsets("order-events")
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": (product["availableStock"] or 0) + 1}])
    assert r.status_code == 409, r.text
    cancelled = httpx.get("http://127.0.0.1:8001/v1/orders", headers=admin, params={"status": "cancelled", "limit": 1}).json()["items"][0]
    assert events_for("order-events", orders_at, cancelled["id"], 2) == ["order_created", "order_cancelled"]
    assert events_for("stock-events", stock_at, cancelled["id"], 1, timeout=3) == []


def test_outbox_drains():
    for port in (8001, 8002):
        deadline = time.time() + 10
        while time.time() < deadline:
            text = httpx.get(f"http://127.0.0.1:{port}/metrics").text
            if "outbox_pending_events 0.0" in text:
                break
            time.sleep(0.5)
        else:
            pytest.fail(f"outbox du port {port} non vidée")

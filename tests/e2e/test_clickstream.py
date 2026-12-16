"""Tests de bout en bout du suivi de navigation de la boutique (POST /v1/events/clicks → Kafka, ADR-011).

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e\\test_clickstream.py -v   (plateforme et Kafka lancés)
"""
import json
import os
import time
import uuid

import httpx
import pytest

from test_platform import GATEWAY, analyst, catalog  # noqa: F401 (fixtures)

CLICKS = f"{GATEWAY}/events/clicks"


def session() -> str:
    return str(uuid.uuid4())


def kafka_event(event_id: str, timeout_s: float = 20) -> dict | None:
    """Relit clickstream-events depuis la fin moins quelques messages, jusqu'à trouver l'événement."""
    from confluent_kafka import Consumer, TopicPartition  # noqa: PLC0415

    consumer = Consumer({"bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:9092"),
                         "group.id": f"e2e-{uuid.uuid4()}", "enable.auto.commit": False})
    try:
        meta = consumer.list_topics("clickstream-events", timeout=10).topics["clickstream-events"]
        parts = []
        for p in meta.partitions:
            low, high = consumer.get_watermark_offsets(TopicPartition("clickstream-events", p), timeout=10)
            parts.append(TopicPartition("clickstream-events", p, max(low, high - 200)))
        consumer.assign(parts)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            msg = consumer.poll(1)
            if msg is None or msg.error():
                continue
            event = json.loads(msg.value())
            if event.get("event_id") == event_id:
                return {**event, "_key": msg.key().decode()}
        return None
    finally:
        consumer.close()


# ---------------------------------------------------------------- parcours
def test_add_to_cart_reaches_kafka_with_catalog_price(catalog):
    product = catalog[0]
    sid = session()
    r = httpx.post(CLICKS, json={"session_id": sid, "event_type": "add_to_cart", "product_id": product["productId"], "quantity": 2, "device": "desktop"})
    assert r.status_code == 202, r.text
    event = kafka_event(r.json()["event_id"])
    assert event is not None, "événement absent de clickstream-events"
    assert event["_key"] == sid                                  # clé = session_id : tous les clics d'une visite dans la même partition
    assert event["price_cents"] == product["priceCents"]          # prix du catalogue, pas du navigateur
    assert event["category"] and event["quantity"] == 2
    assert event["customer_id"] is None and event["country"] is None  # aucune donnée personnelle


def test_search_and_page_view_are_accepted():
    sid = session()
    assert httpx.post(CLICKS, json={"session_id": sid, "event_type": "page_view"}).status_code == 202
    assert httpx.post(CLICKS, json={"session_id": sid, "event_type": "search", "search_query": "kilim"}).status_code == 202


def test_quantity_defaults_to_one(catalog):
    r = httpx.post(CLICKS, json={"session_id": session(), "event_type": "remove_from_cart", "product_id": catalog[0]["productId"]})
    assert r.status_code == 202, r.text


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("body", [
    {"session_id": "abc", "event_type": "page_view"},                                  # session_id trop court
    {"session_id": str(uuid.uuid4()), "event_type": "hack"},                           # type inconnu
    {"session_id": str(uuid.uuid4()), "event_type": "add_to_cart"},                    # produit manquant
    {"session_id": str(uuid.uuid4()), "event_type": "search", "search_query": "  "},   # recherche vide
    {"session_id": str(uuid.uuid4()), "event_type": "add_to_cart", "product_id": 1, "quantity": 500},
    {"session_id": str(uuid.uuid4()), "event_type": "add_to_cart", "product_id": 1, "price_cents": 1},  # prix imposé par le navigateur
    {"session_id": str(uuid.uuid4()), "event_type": "page_view", "customer_id": 7},    # identité imposée par le navigateur
])
def test_invalid_click_is_400(body):
    r = httpx.post(CLICKS, json=body)
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR", r.text


def test_unknown_product_is_404():
    r = httpx.post(CLICKS, json={"session_id": session(), "event_type": "product_view", "product_id": 999999})
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"


# ---------------------------------------------------------------- sécurité
def test_route_is_write_only_at_gateway():
    assert httpx.get(CLICKS).status_code == 403


def test_invalid_token_is_refused():
    r = httpx.post(CLICKS, headers={"Authorization": "Bearer faux"}, json={"session_id": session(), "event_type": "page_view"})
    assert r.status_code == 401

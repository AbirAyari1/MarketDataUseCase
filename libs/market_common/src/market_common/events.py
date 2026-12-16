"""Publication d'événements Kafka (producteur idempotent, acks=all).

Les services Commandes et Stock ne publient plus directement : ils écrivent l'événement dans leur table
outbox, dans la transaction métier, et le relais (outbox.py) l'envoie avec deliver(), qui attend l'accusé.
Si Kafka est arrêté, les services continuent de fonctionner et les événements attendent dans l'outbox.
publish() (sans accusé, au mieux) reste pour les émetteurs sans base, comme le simulateur.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone

from prometheus_client import Counter

from .config import env

log = logging.getLogger("events")

EVENTS_PUBLISHED = Counter("events_published_total", "Événements publiés dans Kafka", ["topic", "event_type"])
EVENTS_FAILED = Counter("events_publish_failures_total", "Événements non publiés", ["topic"])

TOPIC_ORDERS = "order-events"
TOPIC_CLICKS = "clickstream-events"
TOPIC_STOCK = "stock-events"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def envelope(event_type: str, **fields) -> dict:
    return {"event_id": str(uuid.uuid4()), "event_type": event_type, "event_time": now_iso(), "schema_version": 1, **fields}


class EventPublisher:
    def __init__(self, client_id: str):
        self.client_id = client_id
        self._producer = None
        self._lock = threading.Lock()
        self._disabled = env("KAFKA_ENABLED", "true").lower() != "true"

    def _get(self):
        if self._producer is None:
            from confluent_kafka import Producer  # import paresseux : le service démarre même sans la lib

            self._producer = Producer(
                {
                    "bootstrap.servers": env("KAFKA_BOOTSTRAP", "127.0.0.1:9092"),
                    "client.id": self.client_id,
                    "enable.idempotence": True,  # pas de doublon en cas de retry réseau du producteur
                    "acks": "all",
                    "linger.ms": 5,
                    "message.timeout.ms": 5000,
                    "socket.timeout.ms": 2000,
                }
            )
        return self._producer

    def publish(self, topic: str, key: str | int, event: dict) -> None:
        if self._disabled:
            return

        def _delivered(err, msg):
            if err is not None:
                EVENTS_FAILED.labels(topic).inc()
                log.error("événement non livré", extra={"topic": topic, "event_type": event.get("event_type"), "error": str(err)})
            else:
                EVENTS_PUBLISHED.labels(topic, event.get("event_type", "?")).inc()

        try:
            with self._lock:
                producer = self._get()
                producer.produce(topic, key=str(key).encode(), value=json.dumps(event).encode(), on_delivery=_delivered)
                producer.poll(0)
        except Exception as exc:  # BufferError, KafkaException...
            EVENTS_FAILED.labels(topic).inc()
            log.error("publication impossible", extra={"topic": topic, "error": str(exc)})

    def deliver(self, messages: list[tuple[str, str, str, str]], timeout: float = 10.0) -> tuple[int, str | None]:
        """Envoi AVEC accusé, pour le relais outbox : messages = [(topic, key, event_type, json)], dans l'ordre.

        Attend les accusés de Kafka (acks=all) et renvoie (n, erreur) : n = nombre de messages livrés en tête de
        liste, sans trou. Le relais ne marque publiés que ceux-là ; les suivants seront renvoyés (au pire un
        doublon, dédoublonné par event_id), ce qui garde l'ordre par clé.
        """
        results: list[str | None | bool] = [False] * len(messages)  # False = pas d'accusé reçu

        def _cb(i):
            def _delivered(err, msg):
                results[i] = str(err) if err is not None else None
            return _delivered

        error = None
        with self._lock:
            producer = self._get()
            for i, (topic, key, _, value) in enumerate(messages):
                try:
                    producer.produce(topic, key=key.encode(), value=value.encode(), on_delivery=_cb(i))
                except Exception as exc:  # BufferError, KafkaException : on n'envoie pas la suite
                    error = str(exc)
                    break
            remaining = producer.flush(timeout)
        delivered = 0
        for i, r in enumerate(results):
            if r is None:
                delivered += 1
                EVENTS_PUBLISHED.labels(messages[i][0], messages[i][2]).inc()
            else:
                error = error or (r if isinstance(r, str) else f"pas d'accusé de Kafka en {timeout:.0f} s ({remaining} en attente)")
                break
        if delivered < len(messages):
            EVENTS_FAILED.labels(messages[delivered][0]).inc()
        return delivered, error

    def flush(self, timeout: float = 3.0) -> None:
        if self._producer is not None:
            self._producer.flush(timeout)

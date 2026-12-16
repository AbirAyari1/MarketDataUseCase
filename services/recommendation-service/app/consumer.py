"""Mise à jour continue du graphe : consommateur Kafka du topic order-events (groupe recommendation-service).

- Seuls les événements order_paid comptent (une commande refusée ou annulée n'est pas un achat).
- Les commandes payées avant le dernier chargement complet sont ignorées : elles sont déjà dans la photo.
- Effet « exactly-once » : l'offset Kafka est validé APRÈS l'écriture dans Neo4j (au moins une fois), et
  l'écriture est idempotente (nœud :Purchase par commande, vérifié dans la même transaction).
- Neo4j en panne : le message n'est pas validé ; on réessaie le même message jusqu'au retour de Neo4j
  (le retard de lecture se voit dans la métrique reco_consumer_lag).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime

from prometheus_client import Counter, Gauge

from market_common.config import env
from market_common.errors import ApiError
from market_common.events import TOPIC_ORDERS

from .graph import Graph, weight_at
from .loader import Loader

log = logging.getLogger("consumer")

GROUP_ID = "recommendation-service"
EVENTS = Counter("reco_events_total", "Événements commande lus par le service Recommandations", ["outcome"])
LAG = Gauge("reco_consumer_lag", "Messages order-events pas encore lus par le service Recommandations")
RUNNING = Gauge("reco_consumer_running", "1 si le consommateur Kafka tourne")


class OrderEventsConsumer:
    def __init__(self, graph: Graph, loader: Loader):
        self.graph = graph
        self.loader = loader
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self) -> None:
        if env("KAFKA_ENABLED", "true").lower() != "true":
            log.warning("Kafka désactivé : le graphe ne sera mis à jour que par chargement complet")
            return
        self._thread = threading.Thread(target=self._run, name="order-events-consumer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---------------------------------------------------------------- boucle
    def _run(self) -> None:
        from confluent_kafka import Consumer  # import paresseux, comme dans market_common.events

        consumer = Consumer(
            {
                "bootstrap.servers": env("KAFKA_BOOTSTRAP", "127.0.0.1:9092"),
                "group.id": GROUP_ID,
                "client.id": GROUP_ID,
                "enable.auto.commit": False,  # validé à la main, après l'écriture dans Neo4j
                "auto.offset.reset": "earliest",  # premier démarrage : tout relire, les doublons sont filtrés
                "isolation.level": "read_committed",
                "session.timeout.ms": 10000,
            }
        )
        consumer.subscribe([TOPIC_ORDERS])
        RUNNING.set(1)
        log.info("consommateur Kafka démarré", extra={"topic": TOPIC_ORDERS, "group": GROUP_ID})
        last_lag = 0.0
        try:
            while not self._stop.is_set():
                msg = consumer.poll(1.0)
                if time.monotonic() - last_lag > 5:
                    self._update_lag(consumer)
                    last_lag = time.monotonic()
                if msg is None:
                    continue
                if msg.error():
                    self.last_error = str(msg.error())
                    log.warning("erreur Kafka", extra={"error": self.last_error})
                    continue
                while not self._stop.is_set():
                    try:
                        with self.loader.lock:  # pas d'écriture pendant un chargement complet
                            self._handle(msg.value())
                        break
                    except ApiError as exc:  # Neo4j indisponible (ou circuit ouvert) : on garde le message
                        self.last_error = exc.message
                        EVENTS.labels("retry").inc()
                        self._stop.wait(3)
                consumer.commit(message=msg, asynchronous=False)
        except Exception as exc:  # erreur imprévue : visible dans /v1/recommendations/status et les logs
            self.last_error = str(exc)
            log.exception("consommateur Kafka arrêté")
        finally:
            RUNNING.set(0)
            consumer.close()

    def _handle(self, raw: bytes) -> None:
        try:
            event = json.loads(raw)
        except ValueError:
            EVENTS.labels("invalid").inc()
            return
        if event.get("event_type") != "order_paid":
            EVENTS.labels("ignored").inc()
            return
        items = event.get("items")
        if not items:  # événement publié avant l'ajout du champ items : déjà couvert par le chargement complet
            EVENTS.labels("no_items").inc()
            return
        state = self.graph.t0_and_snapshot()
        if state is None:  # graphe jamais chargé : le prochain chargement complet comptera cette commande
            EVENTS.labels("before_snapshot").inc()
            return
        t0, snapshot_at = state
        paid_at = datetime.fromisoformat(event["event_time"])
        if paid_at <= snapshot_at:
            EVENTS.labels("before_snapshot").inc()
            return
        products = sorted({int(i["product_id"]) for i in items})
        added = self.graph.add_purchase(int(event["order_id"]), paid_at, products, weight_at(paid_at, t0))
        EVENTS.labels("applied" if added else "duplicate").inc()
        if added:
            log.info("achat ajouté au graphe", extra={"order_id": event["order_id"], "products": len(products)})

    def _update_lag(self, consumer) -> None:
        try:
            total = 0
            for tp in consumer.assignment():
                low, high = consumer.get_watermark_offsets(tp, timeout=1, cached=False)
                committed = consumer.committed([tp], timeout=1)[0].offset
                total += high - (committed if committed >= 0 else low)
            LAG.set(total)
        except Exception:  # la métrique ne doit jamais arrêter la consommation
            pass

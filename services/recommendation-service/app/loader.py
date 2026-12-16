"""Chargement complet du graphe à partir de l'API du service Commandes (sans données client).

Un service ne lit jamais la base d'un autre : les achats viennent de GET /v1/purchases/snapshot du service
Commandes, appelé avec le compte technique reco-svc (rôle service_account). Ce service n'a aucun accès PostgreSQL.

Lance au démarrage du service si le graphe est vide, ou à la demande : POST /v1/recommendations/rebuild (admin).
Ensuite, le graphe est tenu à jour en continu par le flux Kafka (consumer.py).

Frontière entre le chargement et le flux : le service Commandes lit les achats dans une seule transaction
REPEATABLE READ (une photo figée de sa base) et renvoie l'heure de cette photo (snapshot_at). Le consommateur
Kafka ignore les commandes payées avant cette heure : elles sont déjà dans la photo.

En ligne de commande : .venv\\Scripts\\python -m app.loader   (depuis services\\recommendation-service)
"""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime
from itertools import combinations

from prometheus_client import Gauge

from market_common.config import SERVICE_URLS, env
from market_common.errors import ServiceUnavailable
from market_common.resilience import ResilientClient, ServiceTokenProvider

from .graph import DECAY_PER_SECOND, Graph

log = logging.getLogger("loader")

LAST_REBUILD_SECONDS = Gauge("reco_rebuild_duration_seconds", "Durée du dernier chargement complet du graphe")
LAST_REBUILD_TS = Gauge("reco_rebuild_timestamp_seconds", "Heure du dernier chargement complet du graphe")

# Export de ~6 Mo pour 200 000 commandes : délai large, un seul nouvel essai (lecture idempotente).
SNAPSHOT_TIMEOUT_S = 60.0


def orders_client() -> ResilientClient:
    tokens = ServiceTokenProvider(SERVICE_URLS["auth"], env("RECO_SVC_API_KEY"))
    return ResilientClient(
        "recommendation-service", "orders-service", SERVICE_URLS["orders"], tokens,
        timeout=SNAPSHOT_TIMEOUT_S, retries=1, max_concurrent=1,
    )


def aggregate(purchases: list[list], t0: datetime) -> tuple[list[dict], list[dict]]:
    """Compteurs par produit et par paire de produits achetés ensemble.

    Chaque commande pèse 2^((date - t0) / demi-vie) = exp(lambda * (date - t0)) : les achats récents comptent plus.
    `purchases` : [order_id, created_at en secondes epoch, [product_id distincts]] (format de l'API Commandes).
    """
    t0_epoch = t0.timestamp()
    products: dict[int, list] = {}
    pairs: dict[tuple[int, int], list] = {}
    for _order_id, created_epoch, product_ids in purchases:
        weight = math.exp(DECAY_PER_SECOND * (created_epoch - t0_epoch))
        ids = sorted(set(product_ids))
        for p in ids:
            acc = products.setdefault(p, [0, 0.0])
            acc[0] += 1
            acc[1] += weight
        for a, b in combinations(ids, 2):  # a < b : une seule relation par paire
            acc = pairs.setdefault((a, b), [0, 0.0])
            acc[0] += 1
            acc[1] += weight
    return (
        [{"product_id": p, "orders": n, "weight": w} for p, (n, w) in products.items()],
        [{"a": a, "b": b, "orders": n, "weight": w} for (a, b), (n, w) in pairs.items()],
    )


class Loader:
    """Le verrou est partagé avec le consommateur Kafka : il s'arrête pendant un chargement complet."""

    def __init__(self, graph: Graph, orders: ResilientClient | None = None):
        self.graph = graph
        self.lock = threading.Lock()
        self._orders = orders

    @property
    def orders(self) -> ResilientClient:
        if self._orders is None:  # créé au premier usage : la clé d'API n'est lue que si on charge
            self._orders = orders_client()
        return self._orders

    def fetch_snapshot(self) -> dict:
        response = self.orders.request("GET", "/v1/purchases/snapshot")
        if response.status_code != 200:  # 401/403 : clé d'API ou rôle du compte technique à corriger
            raise ServiceUnavailable("orders-service", f"Export des achats refusé (HTTP {response.status_code})")
        return response.json()

    def rebuild(self) -> dict:
        with self.lock:
            started = time.perf_counter()
            snapshot = self.fetch_snapshot()
            snapshot_at = datetime.fromisoformat(snapshot["snapshot_at"])
            products, pairs = aggregate(snapshot["purchases"], t0=snapshot_at)
            orders = snapshot["orders"]
            self.graph.replace_all(products, pairs, t0=snapshot_at, snapshot_at=snapshot_at, orders=orders)
            elapsed = time.perf_counter() - started
            LAST_REBUILD_SECONDS.set(elapsed)
            LAST_REBUILD_TS.set(time.time())
            summary = {"orders": orders, "products": len(products), "pairs": len(pairs), "duration_s": round(elapsed, 2), "snapshot_at": snapshot_at.isoformat()}
            log.info("graphe rechargé", extra=summary)
            return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    graph = Graph()
    graph.ensure_schema()
    print(Loader(graph).rebuild())
    graph.close()

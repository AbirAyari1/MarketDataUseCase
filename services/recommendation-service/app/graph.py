"""Accès au graphe Neo4j des achats communs.

Modèle (aucune donnée personnelle : ni client, ni montant) :
    (:Product {product_id, orders, weight})
    (:Product)-[:BOUGHT_WITH {orders, weight}]->(:Product)   une relation par paire, de l'id le plus petit au plus grand
    (:Purchase {order_id, at})    commandes déjà comptées depuis Kafka (idempotence des rejeux)
    (:LoadState {name: 'graph'})  date du dernier chargement complet (t0 et frontière snapshot / flux)

Score « achetés ensemble » = similarité cosinus sur des comptages pondérés par l'âge de l'achat :
    score(A, B) = w(A, B) / sqrt(w(A) * w(B))
    w = somme, sur les commandes, de 2^((date de la commande - t0) / demi-vie)
Le dénominateur retire l'effet « produit populaire » (acheté avec tout, donc recommandé partout) ; la
pondération fait compter davantage les achats récents. Les poids sont stockés relativement à t0 (date du
dernier chargement complet) : multiplier tous les poids par une constante ne change pas le score, donc
aucun recalcul n'est nécessaire quand le temps passe.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime

from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError, ServiceUnavailable as Neo4jUnavailable, SessionExpired
from prometheus_client import Counter

from market_common.config import env, env_int
from market_common.errors import ServiceUnavailable
from market_common.resilience import CircuitBreaker, CircuitOpenError

log = logging.getLogger("graph")

HALF_LIFE_DAYS = float(env("RECO_HALF_LIFE_DAYS", "7"))
MIN_ORDERS_TOGETHER = env_int("RECO_MIN_ORDERS_TOGETHER", 3)
DECAY_PER_SECOND = math.log(2) / (HALF_LIFE_DAYS * 86400)

GRAPH_QUERIES = Counter("reco_graph_queries_total", "Requêtes vers Neo4j", ["kind", "outcome"])

SCHEMA = [
    "CREATE CONSTRAINT product_id IF NOT EXISTS FOR (p:Product) REQUIRE p.product_id IS UNIQUE",
    "CREATE CONSTRAINT purchase_order IF NOT EXISTS FOR (p:Purchase) REQUIRE p.order_id IS UNIQUE",
]

RECOMMEND = """
MATCH (a:Product {product_id: $product_id})-[r:BOUGHT_WITH]-(b:Product)
WHERE r.orders >= $min_orders
RETURN b.product_id AS product_id, r.orders AS orders_together, r.weight / sqrt(a.weight * b.weight) AS score
ORDER BY score DESC, orders_together DESC, product_id
LIMIT $limit
"""

# Remplacement complet dans UNE transaction : les lecteurs voient l'ancien graphe jusqu'au commit.
REPLACE_ALL = [
    "MATCH (n) WHERE n:Product OR n:Purchase DETACH DELETE n",
    "UNWIND $products AS p CREATE (:Product {product_id: p.product_id, orders: p.orders, weight: p.weight})",
    """UNWIND $pairs AS r
       MATCH (a:Product {product_id: r.a}), (b:Product {product_id: r.b})
       CREATE (a)-[:BOUGHT_WITH {orders: r.orders, weight: r.weight}]->(b)""",
    """MERGE (s:LoadState {name: 'graph'})
       SET s.t0 = datetime($t0), s.snapshot_at = datetime($snapshot_at), s.loaded_at = datetime(),
           s.orders = $orders, s.half_life_days = $half_life_days""",
]

# Une commande payée arrivée par Kafka. Exécutée seulement si ALREADY_COUNTED ne trouve rien, dans la même
# transaction : une commande rejouée (redémarrage, rejeu Kafka) n'est jamais comptée deux fois.
ALREADY_COUNTED = "MATCH (p:Purchase {order_id: $order_id}) RETURN count(p) > 0 AS done"
ADD_PURCHASE = """
CREATE (:Purchase {order_id: $order_id, at: datetime($at)})
WITH 1 AS one
UNWIND $products AS pid
MERGE (p:Product {product_id: pid})
  ON CREATE SET p.orders = 0, p.weight = 0.0
SET p.orders = p.orders + 1, p.weight = p.weight + $weight
WITH collect(p) AS ps
UNWIND ps AS a
UNWIND ps AS b
WITH a, b WHERE a.product_id < b.product_id
MERGE (a)-[r:BOUGHT_WITH]->(b)
  ON CREATE SET r.orders = 0, r.weight = 0.0
SET r.orders = r.orders + 1, r.weight = r.weight + $weight
"""

STATE = """
OPTIONAL MATCH (s:LoadState {name: 'graph'})
CALL () { MATCH (p:Product) RETURN count(p) AS products }
CALL () { MATCH ()-[r:BOUGHT_WITH]->() RETURN count(r) AS pairs }
CALL () { MATCH (p:Purchase) RETURN count(p) AS streamed }
RETURN s.t0 AS t0, s.snapshot_at AS snapshot_at, s.loaded_at AS loaded_at, s.orders AS orders,
       products, pairs, streamed
"""


def weight_at(moment: datetime, t0: datetime) -> float:
    """Poids d'un achat fait à `moment`, relatif à t0 (1.0 pour un achat fait à t0)."""
    return math.exp(DECAY_PER_SECOND * (moment - t0).total_seconds())


class Graph:
    def __init__(self):
        self.driver = GraphDatabase.driver(
            env("NEO4J_URI", "bolt://127.0.0.1:7687"),
            auth=(env("NEO4J_USER", "neo4j"), env("NEO4J_PASSWORD")),
            connection_timeout=2.0,
            connection_acquisition_timeout=2.0,
            max_transaction_retry_time=3.0,
            notifications_min_severity="WARNING",  # pas les simples informations de plan dans les logs
        )
        self.breaker = CircuitBreaker("recommendation-service", "neo4j")

    def _run(self, kind: str, work, write: bool = False):
        """Appel protégé : circuit breaker (échec immédiat si Neo4j est tombé) et erreur 503 au format commun."""
        try:
            self.breaker.before_call()
        except CircuitOpenError:
            GRAPH_QUERIES.labels(kind, "circuit_open").inc()
            raise ServiceUnavailable("neo4j", "Recommandations momentanément indisponibles")
        try:
            with self.driver.session() as session:
                result = session.execute_write(work) if write else session.execute_read(work)
        except (Neo4jUnavailable, SessionExpired, OSError) as exc:
            self.breaker.on_failure()
            GRAPH_QUERIES.labels(kind, "error").inc()
            log.error("Neo4j injoignable", extra={"kind": kind, "error": str(exc)})
            raise ServiceUnavailable("neo4j", "Recommandations momentanément indisponibles") from exc
        except Neo4jError:
            GRAPH_QUERIES.labels(kind, "error").inc()
            raise
        self.breaker.on_success()
        GRAPH_QUERIES.labels(kind, "ok").inc()
        return result

    def ensure_schema(self) -> None:
        with self.driver.session() as session:
            for statement in SCHEMA:
                session.run(statement).consume()

    def recommend(self, product_id: int, limit: int) -> list[dict]:
        def work(tx):
            rows = tx.run(RECOMMEND, product_id=product_id, min_orders=MIN_ORDERS_TOGETHER, limit=limit)
            return [{**r.data(), "score": round(r["score"], 4)} for r in rows]

        return self._run("recommend", work)

    def state(self) -> dict:
        def work(tx):
            row = tx.run(STATE).single().data()
            return {k: (v.iso_format() if hasattr(v, "iso_format") else v) for k, v in row.items()}

        return self._run("state", work)

    def t0_and_snapshot(self) -> tuple[datetime, datetime] | None:
        def work(tx):
            row = tx.run("MATCH (s:LoadState {name: 'graph'}) RETURN s.t0 AS t0, s.snapshot_at AS snap").single()
            return (row["t0"].to_native(), row["snap"].to_native()) if row else None

        return self._run("state", work)

    def replace_all(self, products: list[dict], pairs: list[dict], t0: datetime, snapshot_at: datetime, orders: int) -> None:
        def work(tx):
            params = {
                "products": products,
                "pairs": pairs,
                "t0": t0.isoformat(),
                "snapshot_at": snapshot_at.isoformat(),
                "orders": orders,
                "half_life_days": HALF_LIFE_DAYS,
            }
            for statement in REPLACE_ALL:
                tx.run(statement, params).consume()

        self._run("rebuild", work, write=True)

    def add_purchase(self, order_id: int, at: datetime, products: list[int], weight: float) -> bool:
        """True si la commande a été ajoutée, False si elle était déjà comptée."""

        def work(tx):
            if tx.run(ALREADY_COUNTED, order_id=order_id).single()["done"]:
                return False
            tx.run(ADD_PURCHASE, order_id=order_id, at=at.isoformat(), products=products, weight=weight).consume()
            return True

        return self._run("purchase", work, write=True)

    def close(self) -> None:
        self.driver.close()

"""Service Recommandations — port 8007. Contrat : contracts/openapi/recommendations.v1.yaml

« Les clients qui ont acheté ceci ont aussi acheté… » : graphe Neo4j des produits achetés ensemble.
Alimentation : chargement complet par l'API du service Commandes (loader.py), puis flux Kafka order-events (consumer.py).
Aucun accès à la base d'un autre service : un service ne lit jamais les données d'un autre, il appelle son API.
Lecture publique comme le catalogue (visiteurs compris) ; rechargement réservé à l'administrateur.
Le graphe ne contient aucune donnée personnelle : seulement des produits et des compteurs (ADR-008).
"""
import logging
import threading

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel

from market_common.app import create_app
from market_common.errors import ApiError
from market_common.security import Principal, require_roles

from .consumer import OrderEventsConsumer
from .graph import HALF_LIFE_DAYS, MIN_ORDERS_TOGETHER, Graph
from .loader import Loader

log = logging.getLogger("recommendations")


# ---------------------------------------------------------------- schémas
class Recommendation(BaseModel):
    product_id: int
    score: float
    orders_together: int


class RecommendationList(BaseModel):
    product_id: int
    items: list[Recommendation]
    algorithm: str
    half_life_days: float
    min_orders_together: int


class GraphStatus(BaseModel):
    products: int
    pairs: int
    orders_loaded: int | None
    orders_streamed: int
    loaded_at: str | None
    snapshot_at: str | None
    consumer_running: bool
    consumer_last_error: str | None


class RebuildResult(BaseModel):
    orders: int
    products: int
    pairs: int
    duration_s: float
    snapshot_at: str


# ---------------------------------------------------------------- dépendances
graph = Graph()
loader = Loader(graph)
consumer = OrderEventsConsumer(graph, loader)

app = create_app(
    "recommendation-service",
    "Made in Tunisia — Recommendations API",
    description="Produits souvent achetés ensemble (graphe Neo4j alimenté par l'API Commandes et Kafka)",
)


def _initial_load() -> None:
    try:
        graph.ensure_schema()
        if graph.t0_and_snapshot() is None:
            log.info("graphe vide : premier chargement complet")
            loader.rebuild()
    except Exception as exc:  # Neo4j ou service Commandes absent : le service démarre quand même (503 sur les lectures)
        log.error("chargement initial impossible", extra={"error": str(exc)})
    consumer.start()


@app.on_event("startup")
def _startup() -> None:
    # En arrière-plan : le service répond tout de suite (health) pendant le chargement.
    threading.Thread(target=_initial_load, name="initial-load", daemon=True).start()


@app.on_event("shutdown")
def _shutdown() -> None:
    consumer.stop()
    graph.close()


# ---------------------------------------------------------------- API
router = APIRouter(prefix="/v1/recommendations", tags=["recommendations"])


@router.get("/products/{product_id}", response_model=RecommendationList)
def bought_together(
    product_id: int = Path(ge=1),
    limit: int = Query(4, ge=1, le=20),
):
    """Public. Liste vide si le produit n'a pas encore assez d'achats communs (ou n'existe pas)."""
    return RecommendationList(
        product_id=product_id,
        items=graph.recommend(product_id, limit),
        algorithm="cosine_time_decay",
        half_life_days=HALF_LIFE_DAYS,
        min_orders_together=MIN_ORDERS_TOGETHER,
    )


@router.get("/status", response_model=GraphStatus)
def status(_: Principal = Depends(require_roles("admin", "analyst"))):
    s = graph.state()
    return GraphStatus(
        products=s["products"],
        pairs=s["pairs"],
        orders_loaded=s["orders"],
        orders_streamed=s["streamed"],
        loaded_at=s["loaded_at"],
        snapshot_at=s["snapshot_at"],
        consumer_running=consumer.running,
        consumer_last_error=consumer.last_error,
    )


@router.post("/rebuild", response_model=RebuildResult)
def rebuild(_: Principal = Depends(require_roles("admin", "service_account"))):
    """Recharge tout le graphe depuis l'API du service Commandes (ex. après un changement de demi-vie)."""
    if loader.lock.locked():
        raise ApiError(409, "REBUILD_IN_PROGRESS", "Un chargement est déjà en cours")
    return loader.rebuild()


app.include_router(router)

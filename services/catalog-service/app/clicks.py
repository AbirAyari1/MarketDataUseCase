"""Suivi de navigation de la boutique : POST /v1/events/clicks → Kafka clickstream-events.
Contrat : contracts/openapi/clickstream.v1.yaml — choix argumentés dans docs/adr/ADR-011.

Pourquoi dans le service Catalogue : c'est lui qui connaît les produits. Il complète l'événement avec la catégorie
et le prix tirés de MongoDB et refuse un produit inconnu : le navigateur n'invente ni prix ni produit.

Rien n'est cru sur parole : l'heure est celle du serveur (fenêtres Spark), l'identité n'est pas lue (aucune donnée
personnelle : customer_id et country restent vides, session_id est un identifiant aléatoire sans lien avec le compte).
Livraison « au mieux » (publish sans accusé) : un clic perdu fausse une statistique, pas une commande.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, model_validator

from market_common.errors import NotFound
from market_common.events import TOPIC_CLICKS, EventPublisher, envelope

from .repository import CatalogRepository

EventType = Literal["page_view", "product_view", "search", "add_to_cart", "remove_from_cart", "checkout_started", "purchase"]
NEEDS_PRODUCT = {"product_view", "add_to_cart", "remove_from_cart", "purchase"}
NEEDS_QUANTITY = {"add_to_cart", "remove_from_cart", "purchase"}


class ClickIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # un champ en trop (prix, client, heure...) est refusé, pas ignoré

    session_id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    event_type: EventType
    product_id: int | None = Field(default=None, ge=1)
    quantity: int | None = Field(default=None, ge=1, le=100)
    search_query: str | None = Field(default=None, max_length=100)
    device: Literal["mobile", "desktop", "tablet"] | None = None

    @model_validator(mode="after")
    def _coherent(self) -> "ClickIn":
        if self.event_type in NEEDS_PRODUCT and self.product_id is None:
            raise ValueError(f"product_id obligatoire pour {self.event_type}")
        if self.event_type == "search" and not (self.search_query or "").strip():
            raise ValueError("search_query obligatoire pour search")
        if self.event_type in NEEDS_QUANTITY and self.quantity is None:
            self.quantity = 1
        return self


class ClickAccepted(BaseModel):
    event_id: str
    event_time: str


def make_router(repo: CatalogRepository) -> APIRouter:
    router = APIRouter(prefix="/v1/events", tags=["clickstream"])
    publisher = EventPublisher("catalog-service-clicks")

    @router.post("/clicks", status_code=202, response_model=ClickAccepted)
    def track_click(body: ClickIn) -> ClickAccepted:
        category = price_cents = None
        if body.product_id is not None:
            product = repo.get(body.product_id)
            if product is None or product.get("status") != "active":
                raise NotFound("Produit inconnu ou retiré de la vente")
            category, price_cents = product.get("category"), product.get("price_cents")
        event = envelope(
            body.event_type,
            session_id=body.session_id,
            customer_id=None,
            product_id=body.product_id,
            category=category,
            price_cents=price_cents,
            quantity=body.quantity if body.event_type in NEEDS_QUANTITY else None,
            search_query=body.search_query.strip() if body.event_type == "search" else None,
            device=body.device,
            country=None,
        )
        publisher.publish(TOPIC_CLICKS, body.session_id, event)
        return ClickAccepted(event_id=event["event_id"], event_time=event["event_time"])

    return router

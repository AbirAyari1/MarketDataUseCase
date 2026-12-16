"""Appels aux services Catalogue, Stock et Paiement (timeout, retry, circuit breaker, bulkhead)."""
from __future__ import annotations

import time
import uuid

from market_common.config import SERVICE_URLS, env, env_int
from market_common.errors import ApiError, ServiceUnavailable
from market_common.resilience import ResilientClient, ServiceTokenProvider

CALLER = "orders-service"
# Échéance d'une demande de paiement : passé ce délai après l'envoi, le Paiement refuse de la traiter (sans écrire).
# Le job de réconciliation attend RECONCILE_GRACE_S > PAYMENT_DEADLINE_S avant de conclure « aucun paiement ».
PAYMENT_DEADLINE_S = env_int("PAYMENT_DEADLINE_S", 30)
_tokens = ServiceTokenProvider(SERVICE_URLS["auth"], env("ORDERS_SVC_API_KEY"))


def _error_from(response) -> ApiError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    return ApiError(response.status_code, body.get("code", "UPSTREAM_ERROR"), body.get("message", response.text[:200]))


class CatalogClient:
    def __init__(self):
        self.http = ResilientClient(CALLER, "catalog-service", SERVICE_URLS["catalog"], _tokens, max_concurrent=10)

    def products(self, product_ids: list[int], trace_id: str | None = None) -> dict[int, dict]:
        """Une seule requête GraphQL avec des alias : p1: product(productId: 1) {...}."""
        fields = "productId name priceCents currency status"
        body = " ".join(f"p{pid}: product(productId: {int(pid)}) {{ {fields} }}" for pid in product_ids)
        response = self.http.request("POST", "/v1/graphql", json={"query": f"{{ {body} }}"}, retryable=True, trace_id=trace_id)
        payload = response.json()
        if response.status_code != 200 or payload.get("errors"):
            message = (payload.get("errors") or [{}])[0].get("message", "erreur catalogue")
            raise ServiceUnavailable("catalog-service", message)
        return {pid: payload["data"][f"p{pid}"] for pid in product_ids if payload["data"].get(f"p{pid}")}


class StockClient:
    def __init__(self):
        self.http = ResilientClient(CALLER, "inventory-service", SERVICE_URLS["inventory"], _tokens, max_concurrent=10)

    def reserve(self, order_id: int, items: list[dict], trace_id: str | None = None) -> None:
        # reserve est idempotent par order_id côté Stock → on peut le réessayer sans risque
        response = self.http.request(
            "POST", "/v1/stock/reserve", json={"order_id": order_id, "items": items}, retryable=True, trace_id=trace_id
        )
        if response.status_code != 200:
            raise _error_from(response)

    def release(self, order_id: int, trace_id: str | None = None) -> str:
        """« released » (stock rendu, ou déjà rendu) ou « nothing_reserved » (404 : aucune réservation À CET INSTANT ;
        si la réservation a expiré côté client, elle peut encore arriver : voir reconciler.py)."""
        response = self.http.request("POST", "/v1/stock/release", json={"order_id": order_id}, retryable=True, trace_id=trace_id)
        if response.status_code == 404:
            return "nothing_reserved"
        if response.status_code != 200:
            raise _error_from(response)
        return "released"

    def commit(self, order_id: int, trace_id: str | None = None) -> None:
        response = self.http.request("POST", "/v1/stock/commit", json={"order_id": order_id}, retryable=True, trace_id=trace_id)
        if response.status_code != 200:
            raise _error_from(response)


class PaymentClient:
    def __init__(self):
        self.http = ResilientClient(CALLER, "payment-service", SERVICE_URLS["payments"], _tokens, max_concurrent=10)

    def pay(self, order_id: int, amount_cents: int, currency: str, key: uuid.UUID, card_number: str | None = None,
            trace_id: str | None = None) -> dict:
        # Échéance calculée UNE fois : les nouveaux essais du client résilient gardent la même (mêmes en-têtes).
        deadline = time.time() + PAYMENT_DEADLINE_S
        response = self.http.request(
            "POST",
            "/v1/payments",
            json={"order_id": order_id, "amount_cents": amount_cents, "currency": currency, "card_number": card_number},
            headers={"Idempotency-Key": str(key),  # → retry autorisé, le paiement ne sera pas encaissé deux fois
                     "X-Request-Deadline": f"{deadline:.3f}"},
            trace_id=trace_id,
        )
        if response.status_code not in (200, 201):
            raise _error_from(response)
        return response.json()

    def find(self, key: uuid.UUID, trace_id: str | None = None) -> dict | None:
        """Paiement enregistré sous cette clé, ou None s'il n'existe pas (lecture seule, jamais d'encaissement)."""
        response = self.http.request("GET", "/v1/payments", params={"idempotency_key": str(key)}, trace_id=trace_id)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise _error_from(response)
        return response.json()

"""Vérification d'un product_id auprès du service Catalogue (pas de clé étrangère entre services).

Le Catalogue (MongoDB) est le seul à savoir si un produit existe : on le lui demande par son API GraphQL,
en lecture publique (seuls les produits actifs sont visibles). Catalogue injoignable → 503 : on ne crée pas
de stock pour un produit qu'on n'a pas pu vérifier.
"""
from __future__ import annotations

from market_common.config import SERVICE_URLS
from market_common.errors import ApiError, ServiceUnavailable
from market_common.resilience import ResilientClient

_http = ResilientClient("inventory-service", "catalog-service", SERVICE_URLS["catalog"], timeout=3.0)


def ensure_product_exists(product_id: int) -> None:
    query = f"{{ product(productId: {int(product_id)}) {{ productId status }} }}"
    response = _http.request("POST", "/v1/graphql", json={"query": query}, retryable=True)
    payload = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
    if response.status_code != 200 or payload.get("errors"):
        raise ServiceUnavailable("catalog-service", "Catalogue indisponible : produit non vérifié")
    if not payload["data"]["product"]:
        raise ApiError(404, "PRODUCT_NOT_FOUND", f"Produit {product_id} absent du catalogue (ou archivé)")

"""Service Catalogue — port 8004, GraphQL sur /v1/graphql. Contrat : contracts/graphql/catalog.graphql
Aussi : photos produits (/v1/media, catalog-media.v1.yaml) et suivi de navigation (/v1/events/clicks, clickstream.v1.yaml)."""
import logging
import time

import jwt
from fastapi import Depends, Request, Response
from starlette.concurrency import run_in_threadpool
from strawberry.fastapi import GraphQLRouter

from market_common.app import create_app
from market_common.config import SERVICE_URLS, env
from market_common.errors import ApiError
from market_common.observability import setup_tracing
from market_common.resilience import ResilientClient, ServiceTokenProvider
from market_common.security import Principal, decode_token, require_roles

log = logging.getLogger("catalog")

from .clicks import make_router as clicks_router
from .repository import CatalogRepository
from .schema import schema


class StockClient:
    """Appels au service Stock avec le compte technique du catalogue."""

    def __init__(self):
        tokens = ServiceTokenProvider(SERVICE_URLS["auth"], env("CATALOG_SVC_API_KEY"))
        self.http = ResilientClient("catalog-service", "inventory-service", SERVICE_URLS["inventory"], tokens)
        # Lecture du stock pour l'AFFICHAGE (un appel par produit) : on n'attend pas un service Stock en panne.
        # 0,5 s, sans nouvel essai, et le même circuit que les écritures : il s'ouvre au 3e échec, la page du
        # catalogue répond alors en ~1,5 s avec « disponibilité inconnue » au lieu de ~7 s (2 s × 3 essais).
        self.read = ResilientClient("catalog-service", "inventory-service", SERVICE_URLS["inventory"], tokens,
                                    timeout=0.5, retries=0, breaker=self.http.breaker)

    def available(self, product_id: int) -> int | None:
        try:
            response = self.read.request("GET", f"/v1/stock/{product_id}")
        except ApiError:
            return None  # dégradation gracieuse : le catalogue reste lisible si Stock est en panne
        return response.json()["available"] if response.status_code == 200 else None

    def delete_product(self, product_id: int) -> int:
        """Supprime le stock d'un produit jamais commandé. 409 PRODUCT_HAS_RESERVATIONS s'il a des réservations."""
        response = self.http.request("DELETE", f"/v1/stock/{product_id}")
        if response.status_code != 200:
            body = response.json()
            raise ApiError(response.status_code, body.get("code", "STOCK_ERROR"), body.get("message", "erreur stock"))
        return response.json()["deleted_lines"]

    def create(self, product_id: int, warehouse_id: int, quantity: int) -> None:
        response = self.http.request(
            "POST", "/v1/stock", json={"product_id": product_id, "warehouse_id": warehouse_id, "quantity": quantity}
        )
        if response.status_code != 201:
            body = response.json()
            raise ApiError(response.status_code, body.get("code", "STOCK_ERROR"), body.get("message", "erreur stock"))


class OrdersClient:
    """Question au service Commandes : un produit a-t-il déjà été commandé ? (jamais de lecture de sa base)"""

    def __init__(self):
        tokens = ServiceTokenProvider(SERVICE_URLS["auth"], env("CATALOG_SVC_API_KEY"))
        self.http = ResilientClient("catalog-service", "orders-service", SERVICE_URLS["orders"], tokens)

    def order_lines(self, product_id: int) -> int:
        response = self.http.request("GET", f"/v1/products/{product_id}/usage")
        if response.status_code != 200:
            raise ApiError(503, "DEPENDENCY_UNAVAILABLE", f"Service Commandes : réponse {response.status_code}")
        return response.json()["order_lines"]


setup_tracing("catalog-service")  # avant le client MongoDB : ses commandes deviennent des étapes des traces
repo = CatalogRepository()
stock_client = StockClient()
orders_client = OrdersClient()

app = create_app("catalog-service", "Made in Tunisia — Catalog API", description="Catalogue artisanal (MongoDB + GraphQL)")


@app.on_event("startup")
def _indexes() -> None:
    repo.ensure_indexes()


def get_context(request: Request) -> dict:
    context = {"repo": repo, "stock_client": stock_client, "orders_client": orders_client, "media": media,
               "principal": None, "auth_error": None}
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        try:
            claims = decode_token(header[7:])
            context["principal"] = Principal(str(claims["sub"]), frozenset(claims["roles"]), header[7:])
            request.state.user_id = str(claims["sub"])
        except jwt.ExpiredSignatureError:
            context["auth_error"] = "Jeton expiré"
        except jwt.InvalidTokenError:
            context["auth_error"] = "Jeton invalide"
    return context


app.include_router(GraphQLRouter(schema, context_getter=get_context), prefix="/v1/graphql")
app.include_router(clicks_router(repo))


class MediaStore:
    """Photos produits dans le bucket S3 (SeaweedFS) catalog-media, clé products/<id>.jpg."""

    BUCKET = env("CATALOG_MEDIA_BUCKET", "catalog-media")

    def __init__(self):
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import boto3  # noqa: PLC0415
            from botocore.config import Config  # noqa: PLC0415

            self._client = boto3.client(
                "s3", endpoint_url=env("S3_ENDPOINT"), aws_access_key_id=env("S3_ACCESS_KEY"),
                aws_secret_access_key=env("S3_SECRET_KEY"), region_name="us-east-1",
                config=Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2}),
            )
        return self._client

    def get(self, key: str):
        from botocore.exceptions import ClientError  # noqa: PLC0415

        try:
            return self.client.get_object(Bucket=self.BUCKET, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NoSuchBucket"):
                return None
            raise ApiError(503, "MEDIA_UNAVAILABLE", "Stockage des photos indisponible") from exc


    def put(self, key: str, body: bytes) -> None:
        from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415

        try:
            self.client.put_object(Bucket=self.BUCKET, Key=key, Body=body, ContentType="image/jpeg")
        except (BotoCoreError, ClientError) as exc:
            raise ApiError(503, "MEDIA_UNAVAILABLE", "Stockage des photos indisponible") from exc

    def delete(self, key: str) -> None:
        """Suppression d'une photo ; une photo absente n'est pas une erreur (S3 : DELETE idempotent)."""
        self.client.delete_object(Bucket=self.BUCKET, Key=key)


media = MediaStore()


@app.get("/v1/media/products/{product_id}.jpg", include_in_schema=True, tags=["media"])
def product_photo(product_id: int) -> Response:
    """Photo d'un produit, lue dans S3. Publique comme la lecture du catalogue."""
    obj = media.get(f"products/{product_id}.jpg")
    if obj is None:
        raise ApiError(404, "NOT_FOUND", "Photo introuvable")
    return Response(
        content=obj["Body"].read(), media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400", "ETag": obj.get("ETag", "")},
    )


MAX_PHOTO_BYTES = 5 * 1024 * 1024


@app.put("/v1/media/products/{product_id}.jpg", tags=["media"])
async def upload_product_photo(product_id: int, request: Request,
                               user: Principal = Depends(require_roles("admin", "catalog_manager"))) -> dict:
    """Photo envoyée depuis l'ordinateur (corps brut image/jpeg, 5 Mo max) : rangée dans S3 sous products/<id>.jpg,
    puis le lien du produit pointe dessus. Le paramètre ?v= change à chaque envoi : le cache (1 jour) ne montre
    jamais l'ancienne photo. Une photo à nous n'a pas de crédit de licence : l'ancien est effacé."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "image/jpeg":
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Photo JPEG attendue (Content-Type: image/jpeg)")
    body = await request.body()
    if len(body) > MAX_PHOTO_BYTES:
        raise ApiError(413, "PHOTO_TOO_LARGE", "Photo trop lourde (5 Mo maximum)")
    if not body.startswith(b"\xff\xd8\xff"):
        raise ApiError(400, "INVALID_IMAGE", "Le fichier n'est pas une image JPEG")
    if not await run_in_threadpool(repo.get, product_id):
        raise ApiError(404, "NOT_FOUND", f"Produit {product_id} introuvable")
    await run_in_threadpool(media.put, f"products/{product_id}.jpg", body)
    url = f"/api/v1/media/products/{product_id}.jpg?v={int(time.time())}"
    await run_in_threadpool(repo.update, product_id, {"image_url": url, "image_credit": None})
    log.info("photo envoyée", extra={"product_id": product_id, "bytes": len(body), "user": user.user_id})
    return {"product_id": product_id, "image_url": url}

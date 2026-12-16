"""Schéma GraphQL (code) conforme au contrat contracts/graphql/catalog.graphql.

Le contrôle d'accès est fait dans CHAQUE résolveur (pas seulement à l'entrée) :
- lecture  : admin, catalog_manager, analyst, logistics, service_account
- écriture : admin, catalog_manager
"""
from __future__ import annotations

import enum
import logging
from datetime import datetime
from typing import Optional

import strawberry
from graphql import GraphQLError
from strawberry.scalars import JSON
from strawberry.types import Info

from market_common.errors import ApiError
from market_common.security import check_roles

log = logging.getLogger("catalog")

# Équipe interne : voit aussi les produits archivés. Visiteurs anonymes et clients (rôle customer) :
# lecture publique limitée aux produits actifs (ce qui est en vente).
STAFF = ("admin", "catalog_manager", "analyst", "logistics", "service_account")
WRITERS = ("admin", "catalog_manager")


def authorize(info: Info, *roles: str):
    if info.context.get("auth_error"):
        raise GraphQLError(info.context["auth_error"], extensions={"code": "UNAUTHENTICATED", "http": 401})
    try:
        check_roles(info.context.get("principal"), *roles)
    except LookupError:
        raise GraphQLError("Jeton absent", extensions={"code": "UNAUTHENTICATED", "http": 401})
    except PermissionError:
        raise GraphQLError(f"Rôle insuffisant (requis : {', '.join(roles)})", extensions={"code": "FORBIDDEN", "http": 403})
    return info.context["principal"]


def public_reader(info: Info) -> bool:
    """Lecture du catalogue ouverte sans compte. Renvoie True si l'appelant fait partie de l'équipe interne.

    Un jeton présent mais invalide ou expiré reste refusé (UNAUTHENTICATED) : on ne le traite pas
    silencieusement comme un visiteur anonyme.
    """
    if info.context.get("auth_error"):
        raise GraphQLError(info.context["auth_error"], extensions={"code": "UNAUTHENTICATED", "http": 401})
    principal = info.context.get("principal")
    return bool(principal and principal.has_any(*STAFF))


@strawberry.enum
class Currency(enum.Enum):
    TND = "TND"
    EUR = "EUR"


@strawberry.enum
class ProductStatus(enum.Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"


@strawberry.type(description="Crédit d'une photo sous licence libre.")
class ImageCredit:
    author: str
    license: str
    source: str


@strawberry.type
class Product:
    id: strawberry.ID
    product_id: int
    name: str
    category: str
    price_cents: int
    currency: Currency
    status: ProductStatus
    tags: list[str]
    description: Optional[str]
    region: Optional[str]
    attributes: Optional[JSON]
    image_url: Optional[str]
    image_credit: Optional[ImageCredit]
    indexed_at: Optional[datetime]

    @strawberry.field(description="Stock disponible, lu via l'API Stock (un appel réseau).")
    def available_stock(self, info: Info) -> Optional[int]:
        return info.context["stock_client"].available(self.product_id)

    @staticmethod
    def from_doc(doc: dict) -> "Product":
        return Product(
            id=strawberry.ID(str(doc["_id"])),
            product_id=doc["product_id"],
            name=doc["name"],
            category=doc["category"],
            price_cents=doc["price_cents"],
            currency=Currency(doc.get("currency", "EUR")),
            status=ProductStatus(doc.get("status", "active")),
            tags=doc.get("tags", []),
            description=doc.get("description"),
            region=doc.get("region"),
            attributes=doc.get("attributes"),
            image_url=doc.get("image_url"),
            image_credit=ImageCredit(**doc["image_credit"]) if doc.get("image_credit") else None,
            indexed_at=doc.get("indexed_at"),
        )


@strawberry.enum
class DeleteOutcome(enum.Enum):
    DELETED = "deleted"    # jamais commandé : document, stock et photo supprimés
    ARCHIVED = "archived"  # déjà commandé : on ne le supprime pas, on l'archive (status inactive)


@strawberry.type(description="Résultat de deleteProduct : supprimé, ou seulement archivé s'il a déjà été commandé.")
class DeleteProductResult:
    product_id: int
    outcome: DeleteOutcome
    order_lines: int
    message: str


@strawberry.type
class ProductPage:
    items: list[Product]
    total: int


@strawberry.type
class Category:
    name: str
    product_count: int


@strawberry.input
class ProductFilter:
    category: Optional[str] = None
    search: Optional[str] = None
    status: Optional[ProductStatus] = ProductStatus.ACTIVE
    region: Optional[str] = None


@strawberry.input
class ProductCreateInput:
    name: str
    category: str
    price_cents: int
    currency: Currency = Currency.EUR  # la boutique vend en euros
    tags: list[str] = strawberry.field(default_factory=list)
    description: Optional[str] = None
    region: Optional[str] = None
    attributes: Optional[JSON] = None
    image_url: Optional[str] = None
    initial_stock: int = 0
    warehouse_id: Optional[int] = None


@strawberry.input
class ProductUpdateInput:
    name: Optional[str] = None
    category: Optional[str] = None
    price_cents: Optional[int] = None
    tags: Optional[list[str]] = None
    description: Optional[str] = None
    region: Optional[str] = None
    attributes: Optional[JSON] = None
    image_url: Optional[str] = None  # "" retire la photo


def _validate_image(url: str | None) -> None:
    """Seulement http(s) ou un chemin local : pas de javascript:, data: ni autre schéma."""
    if url and not (url.startswith(("https://", "http://")) or (url.startswith("/") and not url.startswith("//"))):
        raise GraphQLError("imageUrl doit commencer par https://, http:// ou /", extensions={"code": "BAD_USER_INPUT"})
    if url and len(url) > 500:
        raise GraphQLError("imageUrl trop longue (500 caractères max)", extensions={"code": "BAD_USER_INPUT"})


def _validate_price(price: int | None) -> None:
    if price is not None and price <= 0:
        raise GraphQLError("priceCents doit être positif", extensions={"code": "BAD_USER_INPUT"})


@strawberry.type
class Query:
    @strawberry.field
    def products(self, info: Info, filter: Optional[ProductFilter] = None, limit: int = 20, offset: int = 0) -> ProductPage:
        staff = public_reader(info)
        f = filter or ProductFilter()
        status = (f.status.value if f.status else None) if staff else ProductStatus.ACTIVE.value
        docs, total = info.context["repo"].find(
            category=f.category,
            search=f.search,
            status=status,
            region=f.region,
            limit=max(1, min(limit, 100)),
            offset=max(0, offset),
        )
        return ProductPage(items=[Product.from_doc(d) for d in docs], total=total)

    @strawberry.field
    def product(self, info: Info, product_id: int) -> Optional[Product]:
        staff = public_reader(info)
        doc = info.context["repo"].get(product_id)
        if not doc or (not staff and doc.get("status", "active") != ProductStatus.ACTIVE.value):
            return None  # un produit archivé n'existe pas pour le public
        return Product.from_doc(doc)

    @strawberry.field
    def categories(self, info: Info) -> list[Category]:
        public_reader(info)
        return [Category(name=c["name"], product_count=c["productCount"]) for c in info.context["repo"].categories()]


@strawberry.type
class Mutation:
    @strawberry.mutation
    def create_product(self, info: Info, input: ProductCreateInput) -> Product:
        user = authorize(info, *WRITERS)
        _validate_price(input.price_cents)
        _validate_image(input.image_url)
        if input.initial_stock < 0:
            raise GraphQLError("initialStock doit être positif ou nul", extensions={"code": "BAD_USER_INPUT"})
        repo = info.context["repo"]
        doc = repo.insert(
            {
                "product_id": repo.next_product_id(),
                "name": input.name,
                "category": input.category,
                "price_cents": input.price_cents,
                "currency": input.currency.value,
                "status": "active",
                "tags": input.tags,
                "description": input.description,
                "region": input.region,
                "attributes": input.attributes or {},
                "image_url": input.image_url or None,
            }
        )
        if input.warehouse_id is not None:
            try:
                info.context["stock_client"].create(doc["product_id"], input.warehouse_id, input.initial_stock)
            except ApiError as exc:
                repo.delete(doc["product_id"])  # compensation : pas de produit sans stock
                raise GraphQLError(f"Stock non créé, produit annulé : {exc.message}", extensions={"code": exc.code})
        log.info("produit créé", extra={"product_id": doc["product_id"], "user": user.user_id})
        return Product.from_doc(doc)

    @strawberry.mutation
    def update_product(self, info: Info, product_id: int, input: ProductUpdateInput) -> Product:
        user = authorize(info, *WRITERS)
        _validate_price(input.price_cents)
        _validate_image(input.image_url)
        changes = {
            k: v
            for k, v in {
                "name": input.name,
                "category": input.category,
                "price_cents": input.price_cents,
                "tags": input.tags,
                "description": input.description,
                "region": input.region,
                "attributes": input.attributes,
            }.items()
            if v is not None
        }
        if input.image_url is not None:  # "" → la photo est retirée ; le crédit ne vaut plus pour une autre photo
            changes["image_url"] = input.image_url or None
            changes["image_credit"] = None
        doc = info.context["repo"].update(product_id, changes)
        if not doc:
            raise GraphQLError(f"Produit {product_id} introuvable", extensions={"code": "NOT_FOUND"})
        log.info("produit modifié", extra={"product_id": product_id, "fields": list(changes), "user": user.user_id})
        return Product.from_doc(doc)

    @strawberry.mutation
    def archive_product(self, info: Info, product_id: int) -> Product:
        user = authorize(info, *WRITERS)
        doc = info.context["repo"].update(product_id, {"status": "inactive"})
        if not doc:
            raise GraphQLError(f"Produit {product_id} introuvable", extensions={"code": "NOT_FOUND"})
        log.info("produit archivé", extra={"product_id": product_id, "user": user.user_id})
        return Product.from_doc(doc)

    @strawberry.mutation
    def restore_product(self, info: Info, product_id: int) -> Product:
        """Remise en vente d'un produit archivé : l'archivage n'a touché ni au stock ni aux commandes."""
        user = authorize(info, *WRITERS)
        doc = info.context["repo"].update(product_id, {"status": ProductStatus.ACTIVE.value})
        if not doc:
            raise GraphQLError(f"Produit {product_id} introuvable", extensions={"code": "NOT_FOUND"})
        log.info("produit remis en vente", extra={"product_id": product_id, "user": user.user_id})
        return Product.from_doc(doc)


    @strawberry.mutation
    def delete_product(self, info: Info, product_id: int) -> DeleteProductResult:
        """Supprimer un produit. Déjà commandé (au moins une ligne de commande, quel qu'en soit le statut) : il n'est
        pas supprimé mais archivé. Le service Commandes est interrogé par son API, jamais par sa base.

        1. archivage d'abord : plus aucune nouvelle commande possible pendant la suppression ;
        2. question au service Commandes ; commandé → on s'arrête là (ARCHIVED) ;
        3. sinon : stock supprimé par l'API Stock, photo retirée de S3, document supprimé (DELETED).
        Le product_id n'est jamais réattribué : le compteur ne recule pas.
        """
        user = authorize(info, *WRITERS)
        ctx = info.context
        doc = ctx["repo"].get(product_id)
        if not doc:
            raise GraphQLError(f"Produit {product_id} introuvable", extensions={"code": "NOT_FOUND"})
        if doc.get("status", "active") != ProductStatus.INACTIVE.value:
            ctx["repo"].update(product_id, {"status": ProductStatus.INACTIVE.value})

        def archived(lines: int, why: str) -> DeleteProductResult:
            log.info("suppression refusée, produit archivé", extra={"product_id": product_id, "reason": why, "user": user.user_id})
            return DeleteProductResult(product_id=product_id, outcome=DeleteOutcome.ARCHIVED, order_lines=lines, message=why)

        try:
            lines = ctx["orders_client"].order_lines(product_id)
        except ApiError as exc:
            raise GraphQLError(f"Produit archivé ; suppression impossible tant que le service Commandes ne répond pas ({exc.message})",
                               extensions={"code": "DEPENDENCY_UNAVAILABLE"})
        if lines:
            return archived(lines, f"Déjà commandé ({lines} ligne(s) de commande) : archivé, pas supprimé")
        try:
            ctx["stock_client"].delete_product(product_id)
        except ApiError as exc:
            if exc.code == "PRODUCT_HAS_RESERVATIONS":
                return archived(0, exc.message)
            raise GraphQLError(f"Produit archivé ; stock non supprimé ({exc.message})", extensions={"code": exc.code})
        try:
            ctx["media"].delete(f"products/{product_id}.jpg")
        except Exception as exc:  # photo orpheline sans effet visible (plus aucun lien) : on n'empêche pas la suppression
            log.warning("photo non supprimée", extra={"product_id": product_id, "error": str(exc)})
        ctx["repo"].delete(product_id)
        log.info("produit supprimé", extra={"product_id": product_id, "user": user.user_id})
        return DeleteProductResult(product_id=product_id, outcome=DeleteOutcome.DELETED, order_lines=0,
                                   message="Jamais commandé : produit, stock et photo supprimés")


schema = strawberry.Schema(query=Query, mutation=Mutation)

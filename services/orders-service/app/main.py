"""Service Commandes — port 8001. Contrat : contracts/openapi/orders.v1.yaml"""
import json
import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.orm import Session

from market_common.app import create_app
from market_common.config import pg_url
from market_common.db import make_session_factory, session_dependency
from market_common.errors import ApiError, NotFound
from market_common.outbox import OutboxRelay
from market_common.security import Principal, require_callers, require_roles

from .models import Customer, Order
from .schemas import CustomerOut, CustomerPage, CustomerProfileIn, OrderCreate, OrderOut, OrderPage, OrderStatus, StatusUpdate
from .reconciler import Reconciler
from .service import OUTBOX, OrdersService, payments, stock

SessionLocal = make_session_factory(pg_url("ORDERS_DB_USER", "ORDERS_DB_PASSWORD", "orders_svc"))
get_session = session_dependency(SessionLocal)

app = create_app("orders-service", "Made in Tunisia — Orders API", description="Commandes clients et Saga")

# Job de réconciliation de la Saga (compensations non confirmées), en tâche de fond dans ce service.
reconciler = Reconciler(SessionLocal, stock, payments, lambda session: OrdersService(session))
# Relais outbox : publie dans Kafka les événements écrits avec les commandes (ADR-010).
relay = OutboxRelay(SessionLocal, OUTBOX, "orders-service")


@app.on_event("startup")
def _start_background_jobs() -> None:
    reconciler.start()
    relay.start()


@app.on_event("shutdown")
def _stop_background_jobs() -> None:
    reconciler.stop()
    relay.stop()
router = APIRouter(prefix="/v1", tags=["orders"])

# Rôles internes qui voient toutes les commandes ; le rôle customer ne voit que les siennes.
STAFF_READERS = ("admin", "analyst", "logistics", "service_account")


def _svc(request: Request, session: Session = Depends(get_session)) -> OrdersService:
    return OrdersService(session, getattr(request.state, "trace_id", None))


def _summary(order: Order) -> dict:
    return {
        "id": order.id,
        "reference": order.reference,
        "customer_id": order.customer_id,
        "customer_name": order.customer.name,
        "status": order.status,
        "total_cents": order.total_cents,
        "currency": order.currency.strip(),
        "created_at": order.created_at,
    }


def _customer_out(c: Customer) -> dict:
    return {"id": c.id, "name": c.name, "city": c.city, "country": c.country.strip()}


def _is_customer_only(principal: Principal) -> bool:
    """Vrai pour un compte client : ses droits sont restreints à ses propres données."""
    return principal.has_any("customer") and not principal.has_any(*STAFF_READERS)


def _own_customer_id(principal: Principal, svc: OrdersService) -> int | None:
    customer = svc.own_customer(principal.user_id)
    return customer.id if customer else None


def _detail(order: Order, names: dict[int, str]) -> dict:
    return {
        **_summary(order),
        "failure_reason": order.failure_reason,
        "items": [
            {"product_id": i.product_id, "product_name": names.get(i.product_id), "quantity": i.quantity, "unit_price_cents": i.unit_price_cents}
            for i in order.items
        ],
    }


@router.post("/orders", response_model=OrderOut, status_code=201)
def create_order(
    body: OrderCreate,
    response: Response,
    idempotency_key: uuid.UUID = Header(alias="Idempotency-Key"),
    principal: Principal = Depends(require_roles("admin", "service_account", "customer")),
    svc: OrdersService = Depends(_svc),
):
    if _is_customer_only(principal):
        # Le client commande pour lui-même : son identité vient du jeton, jamais du corps de la requête.
        own_id = _own_customer_id(principal, svc)
        if own_id is None:
            raise ApiError(409, "PROFILE_REQUIRED", "Complétez votre fiche client (PUT /v1/customers/me) avant de commander")
        if body.customer_id is not None and body.customer_id != own_id:
            raise ApiError(403, "FORBIDDEN", "Un client ne peut commander que pour son propre compte")
        if body.card_number is None:
            raise ApiError(400, "CARD_REQUIRED", "Numéro de carte obligatoire pour commander")
        customer_id = own_id
    elif body.customer_id is None:
        raise ApiError(400, "CUSTOMER_REQUIRED", "customer_id est obligatoire")
    else:
        customer_id = body.customer_id
    order, created = svc.create(customer_id, [(i.product_id, i.quantity) for i in body.items], body.currency, idempotency_key,
                                body.card_number)
    if not created:
        response.status_code = 200
    elif order.status == "pending":
        response.status_code = 202  # paiement à l'issue incertaine : décision prise par le job de réconciliation
    return _detail(order, svc.product_names(order))


@router.get("/orders", response_model=OrderPage)
def list_orders(
    status: OrderStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_roles(*STAFF_READERS, "customer")),
    svc: OrdersService = Depends(_svc),
):
    if _is_customer_only(principal):
        own_id = _own_customer_id(principal, svc)
        if own_id is None:
            return {"items": [], "total": 0}
        orders, total = svc.repo.list_orders(status, limit, offset, customer_id=own_id)
    else:
        orders, total = svc.repo.list_orders(status, limit, offset)
    return {"items": [_summary(o) for o in orders], "total": total}


@router.get("/customers", response_model=CustomerPage, tags=["customers"])
def list_customers(
    country: str | None = Query(default=None, pattern=r"^[A-Z]{2}$"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    _: Principal = Depends(require_roles("admin", "service_account")),
    svc: OrdersService = Depends(_svc),
):
    """Clients (sans email : donnée personnelle non nécessaire aux appelants)."""
    customers, total = svc.repo.list_customers(country, limit, offset)
    return {"items": [_customer_out(c) for c in customers], "total": total}


@router.get("/customers/me", response_model=CustomerOut, tags=["customers"])
def get_my_profile(principal: Principal = Depends(require_roles("customer")), svc: OrdersService = Depends(_svc)):
    """Fiche du client connecté (404 tant qu'elle n'a pas été remplie)."""
    customer = svc.own_customer(principal.user_id)
    if customer is None:
        raise NotFound("Fiche client à compléter")
    return _customer_out(customer)


@router.put("/customers/me", response_model=CustomerOut, tags=["customers"])
def save_my_profile(body: CustomerProfileIn, principal: Principal = Depends(require_roles("customer")), svc: OrdersService = Depends(_svc)):
    return _customer_out(svc.save_profile(principal.user_id, body.name, body.city, body.country))


# Statuts qui veulent dire « acheté » (une commande refusée, annulée ou en attente n'est pas un achat)
PURCHASED = ["paid", "preparing", "shipped", "delivered"]


@router.get("/purchases/snapshot", tags=["purchases"])
def purchases_snapshot(_: Principal = Depends(require_callers(services=("reco-svc",)))):
    """Photo cohérente des achats pour le service Recommandations (ADR-008) : quels produits dans quelle commande.

    Aucune donnée client ni montant (minimisation RGPD). Réservée au compte technique reco-svc et absente de la
    gateway : appel de service à service uniquement. Une seule transaction REPEATABLE READ : toutes les lignes
    viennent de la même photo de la base, dont l'heure (snapshot_at) sert de frontière avec le flux Kafka.
    Format compact (tableaux) : ~200 000 commandes tiennent en ~6 Mo sans validation objet par objet.
    """
    with SessionLocal() as session:
        conn = session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        # Première requête de la transaction : elle fige la photo et donne son heure.
        snapshot_at = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
        rows = conn.exec_driver_sql(
            """SELECT o.id, extract(epoch FROM o.created_at)::float8,
                      array_agg(DISTINCT i.product_id ORDER BY i.product_id)
               FROM orders.orders o
               JOIN orders.order_items i ON i.order_id = o.id AND i.order_created_at = o.created_at
               WHERE o.status = ANY(%(statuses)s)
               GROUP BY o.id, o.created_at""",
            {"statuses": PURCHASED},
        ).all()
    body = {"snapshot_at": snapshot_at.isoformat(), "orders": len(rows), "purchases": [[r[0], r[1], r[2]] for r in rows]}
    return Response(json.dumps(body, separators=(",", ":")), media_type="application/json")


@router.get("/products/{product_id}/usage", tags=["purchases"])
def product_usage(product_id: int, _: Principal = Depends(require_callers(services=("catalog-svc",)))):
    """Le produit figure-t-il dans au moins une commande, quel qu'en soit le statut ? Pour le Catalogue, avant de
    supprimer un produit : déjà commandé → archivé, jamais supprimé. Réponse sans aucune donnée de commande.
    Absente de la gateway : appel de service à service uniquement."""
    with SessionLocal() as session:
        lines = session.connection().exec_driver_sql(
            "SELECT count(*) FROM orders.order_items WHERE product_id = %(p)s", {"p": product_id}
        ).scalar_one()
    return {"product_id": product_id, "ordered": lines > 0, "order_lines": lines}


@router.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, principal: Principal = Depends(require_roles(*STAFF_READERS, "customer")), svc: OrdersService = Depends(_svc)):
    order = svc.get(order_id)
    if _is_customer_only(principal) and order.customer_id != _own_customer_id(principal, svc):
        # 404 et non 403 : on ne révèle pas qu'une commande existe chez un autre client.
        raise NotFound(f"Commande {order_id} introuvable")
    return _detail(order, svc.product_names(order))


@router.patch("/orders/{order_id}/status", response_model=OrderOut)
def update_status(
    order_id: int,
    body: StatusUpdate,
    user: Principal = Depends(require_roles("admin", "logistics")),
    svc: OrdersService = Depends(_svc),
):
    order = svc.update_status(order_id, body.status, user.user_id)
    return _detail(order, svc.product_names(order))


app.include_router(router)

"""Service Stock — port 8002. Contrat : contracts/openapi/stock.v1.yaml"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from market_common.app import create_app
from market_common.config import pg_url
from market_common.db import make_session_factory, session_dependency
from market_common.outbox import OutboxRelay
from market_common.security import Principal, require_callers, require_roles

from .catalog import ensure_product_exists

from .schemas import (
    InventoryUpdate,
    OrderRef,
    ProductStockOut,
    ReservationOut,
    ReservationRequest,
    StockCreate,
    StockLineOut,
    StockTransfer,
    StockTransferOut,
    WarehouseOut,
)
from .service import OUTBOX, InventoryService, to_line_out

SessionLocal = make_session_factory(pg_url("INVENTORY_DB_USER", "INVENTORY_DB_PASSWORD", "inventory_svc"))
get_session = session_dependency(SessionLocal)

app = create_app("inventory-service", "Made in Tunisia — Stock API", description="Stock par pièce et entrepôts")
# Relais outbox : publie dans Kafka les événements écrits avec chaque mouvement de stock (ADR-010).
relay = OutboxRelay(SessionLocal, OUTBOX, "inventory-service")


@app.on_event("startup")
def _start_relay() -> None:
    relay.start()


@app.on_event("shutdown")
def _stop_relay() -> None:
    relay.stop()

router = APIRouter(prefix="/v1", tags=["stock"])

READERS = ("admin", "analyst", "logistics", "catalog_manager", "service_account")
# Agir sur une commande (réserver, rendre, confirmer) : le service Commandes, seul propriétaire des order_id
# (Saga et job de réconciliation), ou un administrateur. Les autres comptes techniques sont refusés (403).
ORDER_OWNER = require_callers("admin", services=("orders-svc",))


def _svc(session: Session = Depends(get_session)) -> InventoryService:
    return InventoryService(session)


@router.get("/stock", response_model=list[StockLineOut])
def list_stock(
    low: bool = False,
    warehouse_id: int | None = Query(default=None),
    _: Principal = Depends(require_roles(*READERS)),
    svc: InventoryService = Depends(_svc),
):
    return [to_line_out(s) for s in svc.repo.list_stock(low, warehouse_id)]


@router.post("/stock", response_model=StockLineOut, status_code=201)
def create_stock(body: StockCreate, caller: Principal = Depends(require_roles("admin", "service_account")), svc: InventoryService = Depends(_svc)):
    # Pas de clé étrangère vers le catalogue : le product_id est vérifié par l'API Catalogue. Sauf quand l'appelant
    # EST le Catalogue (création d'un produit) : le propriétaire de l'identifiant fait foi, et le rappeler en
    # pleine mutation GraphQL ferait un aller-retour inutile entre les deux services.
    if caller.service != "catalog-svc":
        ensure_product_exists(body.product_id)
    return to_line_out(svc.create_stock(body.product_id, body.warehouse_id, body.quantity, body.low_threshold))


@router.delete("/stock/{product_id}")
def delete_product_stock(product_id: int, _: Principal = Depends(require_callers(services=("catalog-svc",))), svc: InventoryService = Depends(_svc)):
    """Suppression d'un produit jamais commandé : appelé par le Catalogue seulement (propriétaire des product_id)."""
    return {"product_id": product_id, "deleted_lines": svc.delete_product_stock(product_id)}


@router.get("/stock/{product_id}", response_model=ProductStockOut)
def get_stock(product_id: int, _: Principal = Depends(require_roles(*READERS)), svc: InventoryService = Depends(_svc)):
    lines = svc.product_stock(product_id)
    return {
        "product_id": product_id,
        "available": sum(s.available for s in lines),
        "reserved": sum(s.reserved for s in lines),
        "lines": [to_line_out(s) for s in lines],
    }


@router.put("/inventory/{product_id}", response_model=StockLineOut)
def set_inventory(
    product_id: int,
    body: InventoryUpdate,
    user: Principal = Depends(require_roles("admin", "logistics", "service_account")),
    svc: InventoryService = Depends(_svc),
):
    return to_line_out(svc.set_quantity(product_id, body.warehouse_id, body.quantity, user.user_id))


@router.post("/stock/transfer", response_model=StockTransferOut)
def transfer(body: StockTransfer, user: Principal = Depends(require_roles("admin", "logistics")), svc: InventoryService = Depends(_svc)):
    """Transfert entre entrepôts (ex. désengorger un entrepôt plein). Capacité d'arrivée vérifiée, tout ou rien."""
    source, destination = svc.transfer(body.product_id, body.from_warehouse_id, body.to_warehouse_id, body.quantity, user.user_id)
    return {"product_id": body.product_id, "quantity": body.quantity,
            "source": to_line_out(source), "destination": to_line_out(destination)}


@router.post("/stock/reserve", response_model=ReservationOut)
def reserve(body: ReservationRequest, _: Principal = Depends(ORDER_OWNER), svc: InventoryService = Depends(_svc)):
    status = svc.reserve(body.order_id, [(i.product_id, i.quantity) for i in body.items])
    return {"order_id": body.order_id, "status": status}


@router.post("/stock/release", response_model=ReservationOut)
def release(body: OrderRef, _: Principal = Depends(ORDER_OWNER), svc: InventoryService = Depends(_svc)):
    return {"order_id": body.order_id, "status": svc.release(body.order_id)}


@router.post("/stock/commit", response_model=ReservationOut)
def commit(body: OrderRef, _: Principal = Depends(ORDER_OWNER), svc: InventoryService = Depends(_svc)):
    return {"order_id": body.order_id, "status": svc.commit(body.order_id)}


@router.post("/stock/resync", status_code=202)
def resync(_: Principal = Depends(require_roles("admin", "service_account")), svc: InventoryService = Depends(_svc)):
    """Republie l'état complet du stock dans Kafka (topic stock-events) pour resynchroniser le Data Lake."""
    return {"published": svc.publish_snapshot()}


@router.get("/warehouses", response_model=list[WarehouseOut])
def warehouses(_: Principal = Depends(require_roles("admin", "analyst", "logistics")), svc: InventoryService = Depends(_svc)):
    return svc.warehouses()


app.include_router(router)

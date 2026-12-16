"""Accès aux données du schéma inventory."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Reservation, Stock, Warehouse


class InventoryRepository:
    def __init__(self, session: Session):
        self.session = session

    def list_stock(self, low_only: bool = False, warehouse_id: int | None = None) -> list[Stock]:
        query = select(Stock).order_by(Stock.product_id, Stock.warehouse_id)
        if low_only:
            query = query.where(Stock.quantity - Stock.reserved <= Stock.low_threshold)
        if warehouse_id is not None:
            query = query.where(Stock.warehouse_id == warehouse_id)
        return list(self.session.scalars(query))

    def stock_for_product(self, product_id: int) -> list[Stock]:
        return list(self.session.scalars(select(Stock).where(Stock.product_id == product_id)))

    def stock_line(self, product_id: int, warehouse_id: int, for_update: bool = False) -> Stock | None:
        query = select(Stock).where(Stock.product_id == product_id, Stock.warehouse_id == warehouse_id)
        if for_update:
            query = query.with_for_update()
        return self.session.scalar(query)

    def lock_stock_for_products(self, product_ids: list[int]) -> list[Stock]:
        """Verrouille les lignes dans un ordre fixe (product_id, warehouse_id) pour éviter les interblocages."""
        query = (
            select(Stock)
            .where(Stock.product_id.in_(product_ids))
            .order_by(Stock.product_id, Stock.warehouse_id)
            .with_for_update(of=Stock)
        )
        return list(self.session.scalars(query))

    def reservations_for_order(self, order_id: int, for_update: bool = False) -> list[Reservation]:
        query = select(Reservation).where(Reservation.order_id == order_id).order_by(Reservation.id)
        if for_update:
            query = query.with_for_update()
        return list(self.session.scalars(query))

    def warehouse(self, warehouse_id: int) -> Warehouse | None:
        return self.session.get(Warehouse, warehouse_id)

    def lock_warehouses(self, warehouse_ids: list[int]) -> dict[int, Warehouse]:
        """Verrouille les entrepôts dans l'ordre des id : toute hausse de stock d'un entrepôt passe par ce verrou,
        deux hausses simultanées ne peuvent donc pas dépasser ensemble la capacité."""
        query = select(Warehouse).where(Warehouse.id.in_(warehouse_ids)).order_by(Warehouse.id).with_for_update()
        return {w.id: w for w in self.session.scalars(query)}

    def warehouse_used(self, warehouse_id: int) -> int:
        return int(self.session.scalar(select(func.coalesce(func.sum(Stock.quantity), 0)).where(Stock.warehouse_id == warehouse_id)))

    def warehouses_with_usage(self) -> list[tuple[Warehouse, int]]:
        used = func.coalesce(func.sum(Stock.quantity), 0)
        query = (
            select(Warehouse, used)
            .outerjoin(Stock, Stock.warehouse_id == Warehouse.id)
            .group_by(Warehouse.id)
            .order_by(Warehouse.id)
        )
        return [(w, int(u)) for w, u in self.session.execute(query)]

    def add(self, obj) -> None:
        self.session.add(obj)

"""Accès aux données du schéma orders."""
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Customer, IdempotencyKey, Order


class OrdersRepository:
    def __init__(self, session: Session):
        self.session = session

    def customer(self, customer_id: int) -> Customer | None:
        return self.session.get(Customer, customer_id)

    def customer_by_user(self, user_id: int) -> Customer | None:
        return self.session.scalar(select(Customer).where(Customer.user_id == user_id))

    def list_customers(self, country: str | None, limit: int, offset: int) -> tuple[list[Customer], int]:
        query = select(Customer).order_by(Customer.id)
        count = select(func.count()).select_from(Customer)
        if country:
            query = query.where(Customer.country == country)
            count = count.where(Customer.country == country)
        return list(self.session.scalars(query.limit(limit).offset(offset))), self.session.scalar(count)

    def order(self, order_id: int, for_update: bool = False) -> Order | None:
        query = select(Order).where(Order.id == order_id)
        if for_update:
            query = query.with_for_update(of=Order)
        return self.session.scalar(query)

    def order_by_key(self, key: uuid.UUID) -> Order | None:
        ref = self.session.get(IdempotencyKey, key)
        if not ref:
            return None
        return self.session.scalar(select(Order).where(Order.id == ref.order_id, Order.created_at == ref.order_created_at))

    def list_orders(self, status: str | None, limit: int, offset: int, customer_id: int | None = None) -> tuple[list[Order], int]:
        query = select(Order)
        count = select(func.count()).select_from(Order)
        if customer_id is not None:  # un client ne voit que ses commandes (index idx_orders_customer_id)
            query = query.where(Order.customer_id == customer_id)
            count = count.where(Order.customer_id == customer_id)
        if status:
            query = query.where(Order.status == status)
            count = count.where(Order.status == status)
        rows = self.session.scalars(query.order_by(Order.created_at.desc()).limit(limit).offset(offset))
        return list(rows), self.session.scalar(count)

    def add(self, obj) -> None:
        self.session.add(obj)

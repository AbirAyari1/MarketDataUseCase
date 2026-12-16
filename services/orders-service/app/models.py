"""Tables du schéma orders (rôle PostgreSQL orders_svc). orders est partitionnée par mois sur created_at."""
import uuid
from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Integer,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = {"schema": "orders"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(Text, unique=True)
    city: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(CHAR(2), default="TN")
    user_id: Mapped[int | None] = mapped_column(Integer, unique=True)  # compte auth.users (rôle customer)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = {"schema": "orders"}

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("orders.customers.id"))
    status: Mapped[str] = mapped_column(Text, default="pending")
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(CHAR(3), default="EUR")
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    customer: Mapped[Customer] = relationship(lazy="joined", innerjoin=True)
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", lazy="selectin", cascade="all, delete-orphan")

    @property
    def reference(self) -> str:
        return f"MIT-{self.created_at:%Y}-{self.id:06d}"


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        ForeignKeyConstraint(["order_id", "order_created_at"], ["orders.orders.id", "orders.orders.created_at"], ondelete="CASCADE"),
        {"schema": "orders"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    order_id: Mapped[int] = mapped_column(BigInteger)
    order_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    product_id: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_cents: Mapped[int] = mapped_column(Integer)

    order: Mapped[Order] = relationship(back_populates="items")


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = {"schema": "orders"}

    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[int] = mapped_column(BigInteger)
    order_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SagaCompensation(Base):
    """Compensation Saga à confirmer (migration 009) : reprise par le job de réconciliation (reconciler.py)."""

    __tablename__ = "saga_compensations"
    __table_args__ = {"schema": "orders"}

    order_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text, default="release_stock")  # ou check_payment (migration 010)
    payment_key: Mapped[uuid.UUID | None] = mapped_column(Uuid)

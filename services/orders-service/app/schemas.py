from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from market_common import cards

Currency = Literal["TND", "EUR"]
OrderStatus = Literal["pending", "paid", "payment_failed", "preparing", "shipped", "delivered", "cancelled"]


class OrderItemIn(BaseModel):
    product_id: int = Field(ge=1)
    quantity: int = Field(ge=1, le=100)


class OrderCreate(BaseModel):
    # Obligatoire pour admin/service_account ; facultatif pour un client (déduit de son jeton).
    customer_id: int | None = Field(default=None, ge=1)
    currency: Currency | None = None
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)
    # Numéro tapé par le client (ADR-012) : transmis au service Paiement, jamais enregistré ni renvoyé.
    # Obligatoire pour un client ; facultatif pour admin/service_account (simulateur, tests : paiement accepté).
    card_number: str | None = Field(default=None, repr=False)

    @field_validator("card_number")
    @classmethod
    def _card(cls, v: str | None) -> str | None:
        return None if v is None else cards.check(v)


class OrderItemOut(BaseModel):
    product_id: int
    product_name: str | None = None
    quantity: int
    unit_price_cents: int


class OrderSummaryOut(BaseModel):
    id: int
    reference: str
    customer_id: int
    customer_name: str
    status: OrderStatus
    total_cents: int
    currency: Currency
    created_at: datetime


class OrderOut(OrderSummaryOut):
    items: list[OrderItemOut]
    failure_reason: str | None = None


class OrderPage(BaseModel):
    items: list[OrderSummaryOut]
    total: int


class StatusUpdate(BaseModel):
    status: Literal["preparing", "shipped", "delivered"]


class CustomerOut(BaseModel):
    id: int
    name: str
    city: str | None
    country: str


class CustomerProfileIn(BaseModel):
    """Fiche du client connecté : le strict nécessaire à la livraison et aux analyses par région."""

    name: str = Field(min_length=2, max_length=120)
    city: str | None = Field(default=None, max_length=80)
    country: str = Field(default="TN", pattern=r"^[A-Z]{2}$")


class CustomerPage(BaseModel):
    items: list[CustomerOut]
    total: int

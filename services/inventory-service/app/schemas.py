from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class StockLineOut(BaseModel):
    product_id: int
    warehouse_id: int
    warehouse_name: str
    quantity: int
    reserved: int
    available: int
    low_threshold: int
    updated_at: datetime


class ProductStockOut(BaseModel):
    product_id: int
    available: int
    reserved: int
    lines: list[StockLineOut]


class StockCreate(BaseModel):
    product_id: int = Field(ge=1)
    warehouse_id: int = Field(ge=1)
    quantity: int = Field(ge=0)
    low_threshold: int = Field(default=3, ge=0)


class InventoryUpdate(BaseModel):
    warehouse_id: int = Field(ge=1)
    quantity: int = Field(ge=0)


class StockTransfer(BaseModel):
    product_id: int = Field(ge=1)
    from_warehouse_id: int = Field(ge=1)
    to_warehouse_id: int = Field(ge=1)
    quantity: int = Field(ge=1)


class StockTransferOut(BaseModel):
    product_id: int
    quantity: int
    source: StockLineOut
    destination: StockLineOut


class ReservationItem(BaseModel):
    product_id: int = Field(ge=1)
    quantity: int = Field(ge=1)


class ReservationRequest(BaseModel):
    order_id: int = Field(ge=1)
    items: list[ReservationItem] = Field(min_length=1)


class OrderRef(BaseModel):
    order_id: int = Field(ge=1)


class ReservationOut(BaseModel):
    order_id: int
    status: Literal["reserved", "released", "committed"]


class WarehouseOut(BaseModel):
    id: int
    name: str
    city: str | None
    capacity_units: int
    used_units: int
    fill_rate: float
    status: Literal["normal", "near_saturation"]

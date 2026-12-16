"""Reprise de la Saga et création des partitions, sur une base PostgreSQL jetable (structure de Market, sans données).

Aucun service à lancer : seul PostgreSQL doit tourner. Stock et Paiement sont remplacés par des doublures.
Lancer : .venv\\Scripts\\python -m pytest tests\\integration -v
"""
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import URL, select, text

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "db"), str(ROOT / "services" / "orders-service")]

from backup_restore_test import PG_BIN, connect, env_pg, pg_args  # noqa: E402

from app import reconciler as rec  # noqa: E402
from app import service as svc  # noqa: E402
from app.models import Customer, Order, OrderItem, SagaCompensation  # noqa: E402
from market_common.db import make_session_factory  # noqa: E402
from market_common.errors import Conflict, ServiceUnavailable  # noqa: E402

TEST_DB = f"market_saga_test_{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
def test_db():
    with connect("postgres") as admin:
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    try:
        dump = subprocess.run([str(PG_BIN / "pg_dump.exe"), *pg_args(), "-d", os.environ["PG_DATABASE"], "--schema-only"],
                              check=True, capture_output=True, env=env_pg()).stdout
        subprocess.run([str(PG_BIN / "psql.exe"), *pg_args(), "-d", TEST_DB, "-q", "-v", "ON_ERROR_STOP=1"],
                       input=dump, check=True, capture_output=True, env=env_pg())
        yield TEST_DB
    finally:
        with connect("postgres") as admin:
            admin.execute(f"DROP DATABASE {TEST_DB} WITH (FORCE)")


@pytest.fixture(scope="module")
def factory(test_db):
    url = URL.create("postgresql+psycopg", "orders_svc", os.environ["ORDERS_DB_PASSWORD"],
                     os.environ["PG_HOST"], int(os.environ["PG_PORT"]), test_db)
    maker = make_session_factory(url)  # mêmes réglages de session qu'en production
    yield maker
    maker.kw["bind"].dispose()


class FakeStock:
    def __init__(self):
        self.calls, self.commit_error = [], None

    def reserve(self, order_id, lines, trace_id=None):
        self.calls.append("reserve")

    def release(self, order_id, trace_id=None):
        self.calls.append("release")
        return "released"

    def commit(self, order_id, trace_id=None):
        self.calls.append("commit")
        if self.commit_error:
            raise self.commit_error


class FakePayments:
    def __init__(self):
        self.by_key, self.status = {}, "succeeded"

    def pay(self, order_id, amount, currency, key, card_number=None, trace_id=None):
        return self.by_key.setdefault(key, {"status": self.status, "failure_reason": None})

    def find(self, key, trace_id=None):
        return self.by_key.get(key)


@pytest.fixture
def world(factory, monkeypatch):
    with factory() as s:
        for table in ("saga_compensations", "outbox", "order_items", "idempotency_keys", "orders", "customers"):
            s.execute(text(f"DELETE FROM orders.{table}"))
        s.commit()
    stock, payments = FakeStock(), FakePayments()
    monkeypatch.setattr(svc, "stock", stock)
    monkeypatch.setattr(svc, "payments", payments)
    return factory, stock, payments, rec.Reconciler(factory, stock, payments, lambda s: svc.OrdersService(s))


def new_order(factory, age_s=0):
    key = uuid.uuid4()
    now = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    with factory() as s:
        customer = Customer(name="Test", country="TN")
        s.add(customer)
        s.flush()
        order = Order(customer_id=customer.id, created_at=now, status="pending", currency="EUR", idempotency_key=key, total_cents=1000)
        order.items.append(OrderItem(product_id=1, quantity=1, unit_price_cents=1000, order_created_at=now))
        s.add(order)
        s.commit()
        return order.id, key


def run_saga(factory, order_id, key):
    with factory() as s:
        svc.OrdersService(s)._run_saga(s.scalar(select(Order).where(Order.id == order_id)), key)


def state(factory, order_id):
    with factory() as s:
        return s.scalar(select(Order.status).where(Order.id == order_id)), s.get(SagaCompensation, order_id)


def retry_now(factory, order_id, **fields):
    with factory() as s:
        row = s.get(SagaCompensation, order_id)
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        for name, value in fields.items():
            setattr(row, name, value)
        s.commit()


def test_normal_saga_is_paid(world):
    factory, stock, _, reconciler = world
    order_id, key = new_order(factory)
    run_saga(factory, order_id, key)
    reconciler.run_once()
    assert state(factory, order_id) == ("paid", None)
    assert stock.calls == ["reserve", "commit"]


def test_stock_down_after_payment_is_finished_by_the_job(world):
    factory, stock, payments, reconciler = world
    order_id, key = new_order(factory)
    stock.commit_error = ServiceUnavailable("inventory-service")
    run_saga(factory, order_id, key)
    status, row = state(factory, order_id)
    assert status == "pending" and row.reason == "STOCK_COMMIT_UNCONFIRMED"

    for attempt in (1, 2):  # Stock toujours arrêté : on attend de plus en plus, sans rendre le stock
        retry_now(factory, order_id)
        assert reconciler.run_once() == {"retry": 1}
        assert state(factory, order_id)[1].attempts == attempt

    stock.commit_error = None
    retry_now(factory, order_id)
    assert reconciler.run_once() == {"paid": 1}
    assert state(factory, order_id)[0] == "paid"
    assert "release" not in stock.calls and len(payments.by_key) == 1
    assert reconciler.run_once() == {}


def test_stock_refuses_commit_needs_review(world):
    factory, stock, _, reconciler = world
    order_id, key = new_order(factory, age_s=600)
    stock.commit_error = Conflict("INVALID_TRANSITION", "Réservation déjà released")
    run_saga(factory, order_id, key)
    retry_now(factory, order_id)
    assert reconciler.run_once() == {"needs_review": 1}
    assert reconciler.run_once() == {}  # jamais reprise en boucle
    assert state(factory, order_id)[0] == "pending"


def test_interrupted_after_payment_is_paid(world):
    factory, stock, payments, reconciler = world
    order_id, key = new_order(factory, age_s=600)
    payments.pay(order_id, 1000, "EUR", svc.payment_key_for(key))
    assert reconciler.run_once() == {"paid": 1}
    assert state(factory, order_id)[0] == "paid" and stock.calls == ["commit"]


def test_interrupted_before_payment_releases_stock(world):
    factory, stock, _, reconciler = world
    order_id, _ = new_order(factory, age_s=600)
    assert reconciler.run_once() == {"waiting": 1}
    retry_now(factory, order_id, created_at=datetime.now(timezone.utc) - timedelta(seconds=rec.GRACE_S + 1))
    assert reconciler.run_once() == {"payment_failed": 1}
    assert state(factory, order_id)[0] == "payment_failed" and stock.calls == ["release"]


def test_interrupted_after_compensation_is_resumed(world):
    factory, _, payments, reconciler = world
    order_id, key = new_order(factory, age_s=600)
    payments.status = "failed"
    payments.pay(order_id, 1000, "EUR", svc.payment_key_for(key))
    with factory() as s:
        s.add(SagaCompensation(order_id=order_id, reason="X", done_at=datetime.now(timezone.utc), outcome="released"))
        s.commit()
    assert reconciler.run_once() == {"payment_failed": 1}


def test_saga_in_progress_is_left_alone(world):
    factory, stock, _, reconciler = world
    order_id, _ = new_order(factory, age_s=5)
    assert reconciler.run_once() == {}
    assert state(factory, order_id) == ("pending", None) and stock.calls == []


def test_orders_svc_creates_missing_partition(factory, test_db):
    migration = (ROOT / "db" / "migrations" / "013_partition_maintenance_rights.sql").read_text(encoding="utf-8")
    with connect(test_db) as admin:
        admin.execute(migration)
    with factory() as s:
        assert s.scalar(text("SELECT orders.ensure_partitions('2030-01-01', 2)")) == 2
        assert s.scalar(text("SELECT orders.ensure_partitions('2030-01-01', 2)")) == 0
        with pytest.raises(Exception, match="permission denied|droit refusé"):
            s.execute(text("CREATE TABLE orders.intrus (x int)"))
        s.rollback()


def test_other_roles_cannot_call_it(test_db):
    with psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=test_db,
                         user="lake_reader", password=os.environ["LAKE_DB_PASSWORD"]) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT orders.ensure_partitions('2030-01-01', 1)")

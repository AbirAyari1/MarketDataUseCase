"""Paiement : échéance des demandes et remboursement (suites de la commande 402010, ADR-006).

- Une demande traitée après son échéance (X-Request-Deadline) est refusée SANS rien écrire : aucun paiement ne peut
  apparaître après que le job de réconciliation a conclu « pas de paiement ».
- Le délai de sécurité du job doit dépasser l'échéance : vérifié au démarrage du service Commandes.
- Remboursement : admin seulement, paiement réussi seulement, idempotent.

Lancer : .venv\\Scripts\\python -m pytest tests\\e2e -v
"""
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from test_platform import GATEWAY, admin, analyst, catalog, customer_id, order  # noqa: F401 (fixtures)

PAYMENT = "http://127.0.0.1:8003/v1"
ROOT = Path(__file__).resolve().parents[2]


def service_token(api_key_env: str) -> dict:
    r = httpx.post(f"{GATEWAY}/auth/service-token", headers={"X-API-Key": os.environ[api_key_env]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---------------------------------------------------------------- échéance
def test_expired_payment_request_is_refused_and_nothing_is_written(admin):
    key = str(uuid.uuid4())
    r = httpx.post(
        f"{PAYMENT}/payments",
        headers={**service_token("ORDERS_SVC_API_KEY"), "Idempotency-Key": key, "X-Request-Deadline": f"{time.time() - 1:.3f}"},
        json={"order_id": 999_999_999, "amount_cents": 100, "currency": "EUR"},
    )
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "DEADLINE_EXCEEDED"
    assert httpx.get(f"{GATEWAY}/payments", headers=admin, params={"idempotency_key": key}).status_code == 404


def test_reconciler_refuses_a_grace_shorter_than_the_deadline():
    """Configuration dangereuse (le job conclurait avant l'échéance) : le service Commandes ne démarre pas."""
    env = {**os.environ, "RECONCILE_GRACE_S": "20", "PAYMENT_DEADLINE_S": "30", "KAFKA_ENABLED": "false"}
    r = subprocess.run([sys.executable, "-c", "import app.reconciler"], cwd=ROOT / "services" / "orders-service",
                       env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "RECONCILE_GRACE_S" in r.stderr, r.stderr[-500:]


# ---------------------------------------------------------------- remboursement
def test_refund_requires_admin(analyst):
    assert httpx.post(f"{GATEWAY}/payments/1/refund", headers=analyst, json={"reason": "essai analyste"}).status_code == 403


def test_refund_of_unknown_payment_is_404(admin):
    assert httpx.post(f"{GATEWAY}/payments/999999999/refund", headers=admin, json={"reason": "paiement inconnu"}).status_code == 404


def test_refused_payment_cannot_be_refunded(admin, catalog, customer_id):
    """Un paiement refusé (carte refusée) n'a rien encaissé : 409, il reste failed."""
    product = next((p for p in catalog if (p["availableStock"] or 0) >= 1), None)
    if product is None:
        pytest.skip("aucun produit en stock")
    key = uuid.uuid4()
    r = order(admin, customer_id, [{"product_id": product["productId"], "quantity": 1}], key=str(key),
              card_number="4000000000009995")
    assert r.json()["status"] == "payment_failed", r.text
    payment = httpx.get(f"{GATEWAY}/payments", headers=admin, params={"idempotency_key": str(uuid.uuid5(key, "payment"))}).json()
    refund = httpx.post(f"{GATEWAY}/payments/{payment['id']}/refund", headers=admin, json={"reason": "essai sur un refus"})
    assert refund.status_code == 409 and refund.json()["code"] == "PAYMENT_NOT_REFUNDABLE"
    assert httpx.get(f"{GATEWAY}/payments/{payment['id']}", headers=admin).json()["status"] == "failed"

"""Contrôle JWT + RBAC commun à tous les services (ADR-005), sans base ni service lancé.

401 : jeton absent, expiré, mal signé ou de mauvais type. 403 : jeton valide mais rôle ou service non autorisé.
"""
import time

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from market_common.security import JWT_ALGORITHM, JWT_ISSUER, Principal, require_callers, require_roles

SECRET = "secret-de-test-unitaire-assez-long-pour-hs256"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", SECRET)


def make_token(roles, *, typ="access", lifetime=900, secret=SECRET, svc=None, issuer=JWT_ISSUER):
    now = int(time.time())
    claims = {"iss": issuer, "sub": "42", "roles": roles, "typ": typ, "iat": now, "exp": now + lifetime}
    if svc:
        claims["svc"] = svc
    return jwt.encode(claims, secret, algorithm=JWT_ALGORITHM)


app = FastAPI()


@app.get("/warehouses")
def warehouses(_: Principal = Depends(require_roles("admin", "analyst", "logistics"))):
    return {"ok": True}


@app.post("/stock/reserve")
def reserve(_: Principal = Depends(require_callers("admin", services=("orders-svc",)))):
    return {"ok": True}


client = TestClient(app)


def call(token=None, path="/warehouses", method="get"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return getattr(client, method)(path, headers=headers)


def test_sans_jeton_401():
    r = call()
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_jeton_expire_401():
    r = call(make_token(["admin"], lifetime=-60))
    assert r.status_code == 401
    assert "expiré" in r.json()["detail"]


def test_jeton_mal_signe_401():
    assert call(make_token(["admin"], secret="autre-secret-de-test-assez-long-aussi")).status_code == 401


def test_jeton_d_un_autre_emetteur_401():
    assert call(make_token(["admin"], issuer="quelquun-d-autre")).status_code == 401


def test_jeton_de_renouvellement_refuse_comme_jeton_d_acces():
    assert call(make_token(["admin"], typ="refresh")).status_code == 401


@pytest.mark.parametrize("role", ["admin", "analyst", "logistics"])
def test_role_autorise_200(role):
    assert call(make_token([role])).status_code == 200


@pytest.mark.parametrize("role", ["catalog_manager", "customer", "service_account"])
def test_role_insuffisant_403(role):
    r = call(make_token([role]))
    assert r.status_code == 403
    assert "Rôle insuffisant" in r.json()["detail"]


def test_un_role_parmi_plusieurs_suffit():
    assert call(make_token(["catalog_manager", "analyst"])).status_code == 200


def test_seul_le_service_nomme_peut_reserver():
    """Un compte technique quelconque ne réserve pas de stock : seul orders-svc, propriétaire des order_id."""
    assert call(make_token(["service_account"], svc="orders-svc"), "/stock/reserve", "post").status_code == 200
    assert call(make_token(["service_account"], svc="catalog-svc"), "/stock/reserve", "post").status_code == 403
    assert call(make_token(["admin"]), "/stock/reserve", "post").status_code == 200
    assert call(make_token(["logistics"]), "/stock/reserve", "post").status_code == 403


def test_le_jeton_ne_contient_pas_d_email():
    """Règle du sujet : un JWT est lisible, il ne porte que sub, roles et exp (ici : ce que signe le service Auth)."""
    claims = jwt.decode(make_token(["admin"]), options={"verify_signature": False})
    assert "email" not in claims

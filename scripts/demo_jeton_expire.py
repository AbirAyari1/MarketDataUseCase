"""Démo jury : jeton absent, jeton expiré, mauvais rôle, bon rôle — le même appel GET /api/v1/warehouses.

Le jeton expiré est signé avec JWT_SECRET du .env, comme par le service Auth, mais expiré depuis 100 s :
on n'attend pas 15 minutes devant le jury. Lecture seule, rien n'est modifié.
Lancer : .venv\\Scripts\\python scripts\\demo_jeton_expire.py
"""
import os
import sys
import time
from pathlib import Path

import httpx
import jwt
from dotenv import load_dotenv

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
GATEWAY = "http://127.0.0.1:8090/api/v1"
URL = f"{GATEWAY}/warehouses"


def login(email: str) -> str:
    r = httpx.post(f"{GATEWAY}/auth/login", json={"email": email, "password": os.environ["DEMO_PASSWORD"]})
    r.raise_for_status()
    return r.json()["access_token"]


def expired() -> str:
    now = int(time.time())
    claims = {"iss": "made-in-tunisia-auth", "sub": "1", "roles": ["admin"], "typ": "access", "iat": now - 1000, "exp": now - 100}
    return jwt.encode(claims, os.environ["JWT_SECRET"], algorithm="HS256")


def show(label: str, token: str | None) -> None:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = httpx.get(URL, headers=headers)
    detail = "" if r.status_code == 200 else f"  {r.json().get('message') or r.json().get('detail')}"
    print(f"{label:<38} -> {r.status_code}{detail}")


print(f"Même appel pour tous : GET {URL}\n")
show("1. sans jeton", None)
show("2. jeton admin EXPIRÉ (il y a 100 s)", expired())
show("3. catalog_manager (mauvais rôle)", login(os.environ.get("TEST_CATALOG_EMAIL", "catalogue@madeintunisia.tn")))
show("4. logistics (bon rôle)", login(os.environ.get("TEST_LOGISTICS_EMAIL", "logistique@madeintunisia.tn")))

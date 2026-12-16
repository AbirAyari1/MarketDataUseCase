"""Démonstration jury du service Commandes : Saga et circuit breaker.

1. Une commande PAYÉE (carte 4242) : prix lu dans Catalogue, stock réservé puis sorti, paiement accepté.
2. Une commande REFUSÉE (carte 9995, fonds insuffisants) : le stock réservé est RENDU (compensation Saga).
   Le stock disponible du produit est affiché avant / après : il revient à sa valeur.
3. Panne : arrêt du service Stock (par défaut) ou Paiement (--service payment). Les 1res commandes essaient
   (retry avec attente croissante, timeout de 2 s par appel), puis le CIRCUIT S'OUVRE : les suivantes échouent
   tout de suite, sans appeler le service en panne. Chaque commande reste cohérente (annulée, rien de réservé
   ni payé ; une compensation impossible est confiée au job de réconciliation).
4. Relance du service ; après reset_timeout (15 s) le circuit passe SEMI-OUVERT, un appel d'essai réussit
   → circuit FERMÉ, les commandes repassent.

Usage : .venv\\Scripts\\python scripts\\demo_circuit_breaker.py [--service stock|payment]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
G = "http://127.0.0.1:8090/api/v1"
SERVICES = {  # nom affiché, port, dossier, cible du circuit dans les métriques du service Commandes
    "stock": ("Stock", 8002, "inventory-service", "inventory-service"),
    "payment": ("Paiement", 8003, "payment-service", "payment-service"),
}
PAID_CARD, DECLINED_CARD = "4242424242424242", "4000000000009995"

HEADERS: dict = {}
CUSTOMER_ID = PRODUCT_ID = 0
TARGET = ""


def breaker_state() -> str:
    text = httpx.get("http://127.0.0.1:8001/metrics", timeout=5).text
    m = re.search(rf'circuit_breaker_state\{{caller="orders-service",target="{TARGET}"\}} (\S+)', text)
    return {"0.0": "FERMÉ", "1.0": "SEMI-OUVERT", "2.0": "OUVERT"}.get(m.group(1) if m else "", "FERMÉ (aucun appel)")


def pid_on(port: int) -> int | None:
    out = subprocess.run(["netstat", "-ano"], capture_output=True, encoding="oem", errors="replace").stdout
    for line in out.splitlines():
        if f"127.0.0.1:{port} " in line and "LISTENING" in line:
            return int(line.split()[-1])
    return None


def pick_order() -> tuple[int, int]:
    """Un client et le produit le moins cher ayant du stock, lus via les API."""
    customer = httpx.get(f"{G}/customers", headers=HEADERS, params={"limit": 1}, timeout=20).json()["items"][0]["id"]
    query = "{ products(limit: 100) { items { productId priceCents availableStock } } }"
    items = httpx.post(f"{G}/graphql", headers=HEADERS, json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    product = min((p for p in items if (p["availableStock"] or 0) >= 10), key=lambda p: p["priceCents"])
    return customer, product["productId"]


def available() -> int:
    return httpx.get(f"{G}/stock/{PRODUCT_ID}", headers=HEADERS, timeout=20).json()["available"]


def order(card: str = PAID_CARD) -> dict:
    t0 = time.perf_counter()
    r = httpx.post(f"{G}/orders", headers={**HEADERS, "Idempotency-Key": str(uuid.uuid4())}, timeout=30,
                   json={"customer_id": CUSTOMER_ID, "items": [{"product_id": PRODUCT_ID, "quantity": 1}], "card_number": card})
    body = r.json()
    ref = f"commande {body['id']}" if "id" in body else "annulée (503)"
    print(f"  HTTP {r.status_code}  {ref:<17} {body.get('status', body.get('code'))!s:<17} motif={body.get('failure_reason') or body.get('message', '')!s:<45.45} "
          f"{(time.perf_counter() - t0) * 1000:>6.0f} ms   circuit={breaker_state()}")
    return body


def restart(folder: str, port: int) -> None:
    ps = (f"Start-Process -FilePath '{sys.executable}' -WorkingDirectory '{ROOT / 'services' / folder}' -WindowStyle Hidden "
          f"-ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','{port}' "
          f"-RedirectStandardOutput '{ROOT / 'logs' / (folder + '.log')}' -RedirectStandardError '{ROOT / 'logs' / (folder + '.err.log')}'")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", choices=SERVICES, default="stock", help="service arrêté pendant la démo")
    name, port, folder, target = SERVICES[parser.parse_args().service]
    global CUSTOMER_ID, PRODUCT_ID, TARGET
    TARGET = target
    token = httpx.post(f"{G}/auth/service-token", headers={"X-API-Key": os.environ["STOREFRONT_SVC_API_KEY"]}, timeout=60).json()["access_token"]
    HEADERS["Authorization"] = f"Bearer {token}"
    CUSTOMER_ID, PRODUCT_ID = pick_order()
    print(f"Commandes de test : client {CUSTOMER_ID}, produit {PRODUCT_ID} (choisis dans la base)")

    print(f"\n1) Commande PAYÉE (carte 4242) — stock disponible du produit : {available()}")
    order(PAID_CARD)
    print(f"   stock disponible après : {available()} (une pièce est sortie)")

    before = available()
    print(f"\n2) Commande REFUSÉE (carte 9995, fonds insuffisants) — stock disponible avant : {before}")
    order(DECLINED_CARD)
    after = available()
    print(f"   stock disponible après : {after} → {'RENDU (compensation Saga)' if after == before else 'ÉCART'}")

    pid = pid_on(port)
    print(f"\n3) PANNE : arrêt du service {name} (port {port}, pid {pid}) — circuit {breaker_state()}")
    subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"], capture_output=True)
    time.sleep(1)
    for _ in range(4):
        order(PAID_CARD)
    print("   → les 1res commandes ont essayé (retry), puis le circuit s'est ouvert : les suivantes échouent tout de suite.")

    print(f"\n4) Relance du service {name}")
    restart(folder, port)
    print("   service relancé ; attente de la fin du délai du circuit (15 s)…")
    time.sleep(16)
    print(f"   circuit = {breaker_state()} → la commande suivante sert d'appel d'essai")
    order(PAID_CARD)
    order(PAID_CARD)


if __name__ == "__main__":
    main()

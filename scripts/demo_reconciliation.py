"""Démonstration : une compensation Saga qui échoue est rattrapée par le job de réconciliation.

Le cas reproduit est celui vu sous charge : le service Stock ne répond pas à temps, la Saga annule la commande
et tente de rendre le stock, sans succès ; puis la réservation partie avant le timeout finit par être écrite.
Sans job de réconciliation, ce stock restait bloqué pour toujours sur une commande annulée.

1. Arrête le service Stock (port 8002) et passe une commande : réservation impossible → commande annulée
   (STOCK_UNAVAILABLE), compensation impossible → enregistrée dans orders.saga_compensations.
2. Relance le service Stock, puis rejoue la réservation « en retard » (la requête qui était en vol).
   Le stock de la commande annulée est alors bloqué.
3. Le job de réconciliation (toutes les 10 s) rend le stock : disponible revenu à sa valeur de départ.

Usage : .venv\\Scripts\\python scripts\\demo_reconciliation.py
"""
from __future__ import annotations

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
STOCK_PORT = 8002


def pid_on(port: int) -> int | None:
    out = subprocess.run(["netstat", "-ano"], capture_output=True, encoding="oem", errors="replace").stdout
    for line in out.splitlines():
        if f"127.0.0.1:{port} " in line and "LISTENING" in line:
            return int(line.split()[-1])
    return None


def metric(name: str) -> float:
    m = re.search(rf"^{re.escape(name)} (\S+)$", httpx.get("http://127.0.0.1:8001/metrics").text, re.M)
    return float(m.group(1)) if m else float("nan")


def available(headers: dict, product_id: int) -> int:
    return httpx.get(f"{G}/stock/{product_id}", headers=headers).json()["available"]


def wait_stock_up() -> None:
    for _ in range(30):
        try:
            if httpx.get(f"http://127.0.0.1:{STOCK_PORT}/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    sys.exit("le service Stock n'a pas redémarré")


def main() -> None:
    login = httpx.post(f"{G}/auth/login", json={"email": os.environ["TEST_ADMIN_EMAIL"], "password": os.environ["DEMO_PASSWORD"]})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    customer = httpx.get(f"{G}/customers", headers=headers, params={"limit": 1}).json()["items"][0]["id"]
    query = "{ products(limit: 100) { items { productId name priceCents availableStock } } }"
    items = httpx.post(f"{G}/graphql", headers=headers, json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    product = min((p for p in items if (p["availableStock"] or 0) >= 5), key=lambda p: p["priceCents"])
    pid = product["productId"]
    before = available(headers, pid)
    print(f"Produit de test : {product['name']} (id {pid}), disponible = {before}")

    print(f"\n1) Panne : arrêt du service Stock (pid {pid_on(STOCK_PORT)}), puis une commande")
    subprocess.run(["taskkill", "/PID", str(pid_on(STOCK_PORT)), "/F"], capture_output=True)
    time.sleep(1)
    r = httpx.post(f"{G}/orders", headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                   json={"customer_id": customer, "items": [{"product_id": pid, "quantity": 2}]}, timeout=30)
    print(f"   HTTP {r.status_code} {r.json().get('code', r.json().get('status'))}")
    order = httpx.get(f"{G}/orders", headers=headers, params={"status": "cancelled", "limit": 1}).json()["items"][0]
    print(f"   commande {order['id']} : statut {order['status']} — compensations en attente : {metric('saga_compensations_pending{action="release_stock"}'):.0f}"
          " (mis à jour toutes les 10 s)")

    print("\n2) Relance du service Stock, puis arrivée de la réservation « en retard »")
    subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(STOCK_PORT)],
        cwd=ROOT / "services" / "inventory-service",
        stdout=open(ROOT / "logs" / "inventory-service.log", "a"), stderr=open(ROOT / "logs" / "inventory-service.err.log", "a"),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    wait_stock_up()
    late = httpx.post(f"{G}/stock/reserve", headers=headers, json={"order_id": order["id"], "items": [{"product_id": pid, "quantity": 2}]})
    print(f"   réservation tardive : {late.json().get('status')} → disponible = {available(headers, pid)} (2 pièces bloquées"
          " par une commande annulée)")

    print("\n3) Le job de réconciliation reprend la compensation (toutes les 10 s, attente doublée après chaque échec)")
    start = time.monotonic()
    while time.monotonic() - start < 240:
        now = available(headers, pid)
        if now == before:
            print(f"   stock rendu après {time.monotonic() - start:.0f} s : disponible = {now} (valeur de départ)")
            released = metric('saga_reconciliations_total{action="release_stock",outcome="released"}')
            print(f"   compensations rattrapées depuis le démarrage du service : {released:.0f}")
            return
        time.sleep(2)
    print(f"   ÉCHEC : disponible = {available(headers, pid)} au lieu de {before} après 4 min (voir logs\\orders-service.log)")
    sys.exit(1)


if __name__ == "__main__":
    main()

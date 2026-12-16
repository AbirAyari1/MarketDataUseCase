"""Démonstration : paiement à l'issue incertaine (la requête est partie, la réponse s'est perdue).

Sans traitement, la Saga annulait la commande et rendait le stock… alors que le client avait peut-être payé.
Maintenant la commande reste « pending » (HTTP 202, motif PAYMENT_UNCERTAIN) avec son stock réservé, et le job
de réconciliation relit le paiement par sa clé d'idempotence pour trancher.

1. Relance le service Paiement en mode panne (PAYMENT_CHAOS_DELAY_S=3) : il enregistre le paiement mais répond
   après 3 s, au-delà du timeout de 2 s du service Commandes → réponse perdue, 3 essais.
2. Scénario A : carte de test acceptée → paiement réussi mais inconnu de Commandes → pending ;
   le job relit le paiement → stock confirmé, commande paid.
3. Scénario B : carte de test refusée (fonds insuffisants) → paiement refusé, réponse perdue → pending ;
   le job relit le refus → stock rendu, commande payment_failed.
4. Relance le service Paiement normalement.

Usage : .venv\\Scripts\\python scripts\\demo_payment_uncertain.py
"""
from __future__ import annotations

import os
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
PAYMENT_PORT = 8003


def pid_on(port: int) -> int | None:
    out = subprocess.run(["netstat", "-ano"], capture_output=True, encoding="oem", errors="replace").stdout
    for line in out.splitlines():
        if f"127.0.0.1:{port} " in line and "LISTENING" in line:
            return int(line.split()[-1])
    return None


def restart_payment(chaos_delay_s: float) -> None:
    pid = pid_on(PAYMENT_PORT)
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        time.sleep(1)
    env = {**os.environ, "PAYMENT_CHAOS_DELAY_S": str(chaos_delay_s)}
    subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PAYMENT_PORT)],
        cwd=ROOT / "services" / "payment-service", env=env,
        stdout=open(ROOT / "logs" / "payment-service.log", "a"), stderr=open(ROOT / "logs" / "payment-service.err.log", "a"),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    for _ in range(30):
        try:
            if httpx.get(f"http://127.0.0.1:{PAYMENT_PORT}/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    sys.exit("le service Paiement n'a pas redémarré")


def scenario(headers: dict, customer: int, product: dict, quantity: int, expected: str, card_number: str = "4242424242424242") -> bool:
    pid = product["productId"]
    def stock() -> dict:
        body = httpx.get(f"{G}/stock/{pid}", headers=headers).json()
        return {"reserved": body["reserved"], "quantity": sum(line["quantity"] for line in body["lines"])}

    before = stock()
    t0 = time.perf_counter()
    r = httpx.post(f"{G}/orders", headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                   json={"customer_id": customer, "items": [{"product_id": pid, "quantity": quantity}],
                         "card_number": card_number}, timeout=60)
    order = r.json()
    print(f"   HTTP {r.status_code} en {time.perf_counter() - t0:.1f} s : commande {order.get('id')} {order.get('status')} "
          f"(motif {order.get('failure_reason')}) — réservé {stock()['reserved'] - before['reserved']:+d}")
    if r.status_code != 202:
        print("   ÉCHEC : la commande aurait dû rester en attente (202)")
        return False
    start = time.monotonic()
    while time.monotonic() - start < 240:
        status = httpx.get(f"{G}/orders/{order['id']}", headers=headers).json()["status"]
        if status != "pending":
            after = stock()
            print(f"   tranchée par le job après {time.monotonic() - start:.0f} s : {status} — en stock {after['quantity'] - before['quantity']:+d}, "
                  f"réservé {after['reserved'] - before['reserved']:+d}")
            return status == expected
        time.sleep(2)
    print("   ÉCHEC : toujours pending après 4 min (voir logs\\orders-service.log)")
    return False


def main() -> None:
    login = httpx.post(f"{G}/auth/login", json={"email": os.environ["TEST_ADMIN_EMAIL"], "password": os.environ["DEMO_PASSWORD"]})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    customer = httpx.get(f"{G}/customers", headers=headers, params={"limit": 1}).json()["items"][0]["id"]
    query = "{ products(limit: 100) { items { productId name priceCents availableStock } } }"
    items = httpx.post(f"{G}/graphql", headers=headers, json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    in_stock = [p for p in items if (p["availableStock"] or 0) >= 3]
    if len(in_stock) < 2:
        sys.exit("pas assez de produits en stock pour la démonstration")
    cheap = min(in_stock, key=lambda p: p["priceCents"])
    pricey = max(in_stock, key=lambda p: p["priceCents"])

    print("1) Service Paiement relancé en mode panne : il encaisse, puis répond après 3 s (timeout côté Commandes : 2 s)")
    restart_payment(3)
    ok = True
    try:
        print(f"\n2) Scénario A — {cheap['name']} x1 : le paiement réussit mais la réponse se perd")
        ok &= scenario(headers, customer, cheap, 1, "paid")
        print(f"\n3) Scénario B — {pricey['name']} x1, carte refusée (fonds insuffisants) : refus, réponse perdue")
        ok &= scenario(headers, customer, pricey, 1, "payment_failed", "4000000000009995")
    finally:
        print("\n4) Service Paiement relancé normalement")
        restart_payment(0)
    print("\nRésultat :", "les deux commandes ont été tranchées correctement" if ok else "ÉCHEC")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

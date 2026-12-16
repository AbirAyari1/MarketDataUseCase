"""Démonstration : Kafka arrêté, aucune commande ni aucun événement perdu (outbox transactionnel, ADR-010).

1. Note la position de fin du topic order-events, puis ARRÊTE Kafka (processus du port 9092).
2. Passe 3 commandes payées : elles réussissent (le client ne voit pas la panne). Leurs événements sont écrits
   dans orders.outbox et inventory.outbox, dans la transaction de la commande, et attendent.
3. Relance Kafka : les relais publient tout ce qui attendait, dans l'ordre.
4. Relit order-events depuis la position notée : chaque commande y est, avec order_created puis order_paid.

Avant l'outbox, ces événements étaient perdus : le Data Lake, le streaming et le graphe Neo4j ne voyaient
jamais ces commandes. La démo consomme 3 pièces de stock.

Usage : .venv\\Scripts\\python scripts\\demo_outbox.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
from confluent_kafka import Consumer, TopicPartition
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
G = "http://127.0.0.1:8090/api/v1"
TOPIC = "order-events"
KAFKA = "127.0.0.1:9092"


def pid_on(port: int) -> int | None:
    out = subprocess.run(["netstat", "-ano"], capture_output=True, encoding="oem", errors="replace").stdout
    for line in out.splitlines():
        if f"127.0.0.1:{port} " in line and "LISTENING" in line:
            return int(line.split()[-1])
    return None


def metric(port: int, name: str) -> float:
    m = re.search(rf"^{re.escape(name)} (\S+)$", httpx.get(f"http://127.0.0.1:{port}/metrics").text, re.M)
    return float(m.group(1)) if m else float("nan")


def pending() -> tuple[float, float]:
    return metric(8001, "outbox_pending_events"), metric(8002, "outbox_pending_events")


def consumer() -> Consumer:
    return Consumer({"bootstrap.servers": KAFKA, "group.id": f"demo-outbox-{uuid.uuid4()}", "enable.auto.commit": False})


def end_offsets() -> dict[int, int]:
    c = consumer()
    parts = c.list_topics(TOPIC, timeout=10).topics[TOPIC].partitions
    offsets = {p: c.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=10)[1] for p in parts}
    c.close()
    return offsets


def events_since(offsets: dict[int, int], order_ids: set[int]) -> dict[int, list[str]]:
    c = consumer()
    c.assign([TopicPartition(TOPIC, p, o) for p, o in offsets.items()])
    ends = {p: c.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=10)[1] for p in offsets}
    seen: dict[int, list[str]] = {o: [] for o in order_ids}
    done = {p for p in offsets if offsets[p] >= ends[p]}
    deadline = time.time() + 30
    while len(done) < len(offsets) and time.time() < deadline:
        msg = c.poll(1.0)
        if msg is None or msg.error():
            continue
        event = json.loads(msg.value())
        if event.get("order_id") in seen:
            seen[event["order_id"]].append(event["event_type"])
        if msg.offset() + 1 >= ends[msg.partition()]:
            done.add(msg.partition())
    c.close()
    return seen


def main() -> None:
    login = httpx.post(f"{G}/auth/login", json={"email": os.environ["TEST_ADMIN_EMAIL"], "password": os.environ["DEMO_PASSWORD"]})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    customer = httpx.get(f"{G}/customers", headers=headers, params={"limit": 1}).json()["items"][0]["id"]
    query = "{ products(limit: 100) { items { productId name priceCents availableStock } } }"
    items = httpx.post(f"{G}/graphql", headers=headers, json={"query": query}, timeout=20).json()["data"]["products"]["items"]
    product = min((p for p in items if (p["availableStock"] or 0) >= 5), key=lambda p: p["priceCents"])
    print(f"Produit de test : {product['name']} (id {product['productId']})")

    offsets = end_offsets()
    print(f"\n1) Fin actuelle de {TOPIC} : {offsets}. Arrêt de Kafka (pid {pid_on(9092)})")
    subprocess.run(["taskkill", "/PID", str(pid_on(9092)), "/F"], capture_output=True)
    time.sleep(2)
    print(f"   Kafka écoute encore : {'oui' if pid_on(9092) else 'non'}")

    print("\n2) Trois commandes pendant la panne")
    order_ids = set()
    for _ in range(3):
        t = time.perf_counter()
        r = httpx.post(f"{G}/orders", headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                       json={"customer_id": customer, "items": [{"product_id": product["productId"], "quantity": 1}]}, timeout=30)
        body = r.json()
        order_ids.add(body["id"])
        print(f"   HTTP {r.status_code} commande {body['id']} : {body['status']} ({(time.perf_counter() - t) * 1000:.0f} ms)")
    for _ in range(20):  # jauge relue par le relais à chaque essai ; le premier essai attend Kafka 5 s
        o, s = pending()
        if o >= 2 * len(order_ids):
            break
        time.sleep(1)
    print(f"   événements en attente dans l'outbox : Commandes {o:.0f}, Stock {s:.0f} (rien n'est perdu, rien n'est publié)")

    print("\n3) Relance de Kafka")
    t0 = time.monotonic()
    subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "scripts" / "start-kafka.ps1")],
                   capture_output=True, timeout=180)
    print(f"   Kafka relancé en {time.monotonic() - t0:.0f} s ; attente de la publication (nouvel essai au plus toutes les 30 s)")
    t1 = time.monotonic()
    while time.monotonic() - t1 < 90:
        o, s = pending()
        if o == 0 and s == 0:
            print(f"   outbox vide {time.monotonic() - t1:.0f} s après le redémarrage de Kafka")
            break
        time.sleep(2)
    else:
        sys.exit(f"   ÉCHEC : encore {o:.0f} + {s:.0f} événements en attente (voir logs\\orders-service.log)")

    print(f"\n4) Relecture de {TOPIC} depuis la position notée avant la panne")
    seen = events_since(offsets, order_ids)
    ok = True
    for oid in sorted(seen):
        types = seen[oid]
        good = types[:2] == ["order_created", "order_paid"]
        ok &= good
        print(f"   commande {oid} : {' → '.join(types) or 'AUCUN événement'} {'OK' if good else 'MANQUANT'}")
    print("\nRésultat :", "aucun événement perdu, ordre respecté" if ok else "ÉCHEC")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

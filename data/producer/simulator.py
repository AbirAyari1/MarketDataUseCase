"""Simulateur de trafic de la boutique Made in Tunisia.

Chaque session : visite → produits consultés → (parfois) ajout au panier → (parfois) passage en caisse.
- Les clics sont publiés dans Kafka (topic clickstream-events, clé = session_id).
- Les achats passent par la vraie API (gateway → service Commandes) : les événements de commande
  et de stock sont donc produits par les services eux-mêmes, pas inventés ici.
- Les paniers non validés deviennent des paniers abandonnés (détectés par Spark).
- Affinités : après le premier produit consulté, les suivants sont souvent de la même catégorie
  (--affinity, 0,7 par défaut ; 0 = au hasard). Les catégories sont lues dans le catalogue, pas écrites ici.
  C'est ce qui donne du sens au graphe « achetés ensemble » du service Recommandations (ADR-008).

Usage :
  .venv\\Scripts\\python data\\producer\\simulator.py                  # trafic normal, sans fin
  .venv\\Scripts\\python data\\producer\\simulator.py --rate 5 --minutes 2
  .venv\\Scripts\\python data\\producer\\simulator.py --spike           # pic de commandes (alerte)
  .venv\\Scripts\\python data\\producer\\simulator.py --declined-cards  # cartes refusées : échecs de paiement en série
  .venv\\Scripts\\python data\\producer\\simulator.py --card-testing    # chaque client essaie 3 cartes refusées : fraude
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from confluent_kafka import Producer
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8090")
TOPIC = "clickstream-events"
# Paramètre de simulation (comportement des visiteurs), pas une donnée métier.
# Clients, pays, produits et prix sont lus dans les bases via les API.
DEVICE_MIX = {"mobile": 0.6, "desktop": 0.3, "tablet": 0.1}
AFFINITY = 0.7  # probabilité que le produit suivant d'une session soit de la même catégorie que le premier


class Storefront:
    def __init__(self):
        self.http = httpx.Client(base_url=GATEWAY, timeout=10)
        self._token, self._expires = None, 0.0
        self.producer = Producer({"bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:9092"), "enable.idempotence": True, "acks": "all", "linger.ms": 20})
        self.products = self._catalog()
        self.customers = self._customers()
        self.affinity = AFFINITY
        self.stats = {"sessions": 0, "clicks": 0, "orders": 0, "paid": 0, "failed": 0, "refused": 0, "abandoned": 0}

    # ---------------------------------------------------------- API
    def token(self) -> str:
        if not self._token or time.time() > self._expires - 60:
            r = self.http.post("/api/v1/auth/service-token", headers={"X-API-Key": os.environ["STOREFRONT_SVC_API_KEY"]})
            r.raise_for_status()
            self._token, self._expires = r.json()["access_token"], time.time() + r.json()["expires_in"]
        return self._token

    def _catalog(self) -> list[dict]:
        query = "{ products(limit: 100) { items { productId name category priceCents } } }"
        r = self.http.post("/api/v1/graphql", json={"query": query}, headers={"Authorization": f"Bearer {self.token()}"})
        r.raise_for_status()
        return r.json()["data"]["products"]["items"]

    def _customers(self) -> list[dict]:
        """Clients réels de la base (service Commandes) : identifiant et pays, jamais l'email."""
        customers, offset = [], 0
        while True:
            r = self.http.get("/api/v1/customers", params={"limit": 1000, "offset": offset}, headers={"Authorization": f"Bearer {self.token()}"})
            r.raise_for_status()
            page = r.json()
            customers += page["items"]
            offset += len(page["items"])
            if offset >= page["total"] or not page["items"]:
                return customers

    def search_terms(self) -> list[str]:
        """Recherches plausibles déduites du catalogue (catégories et premier mot des produits)."""
        return sorted({p["category"].lower() for p in self.products} | {p["name"].split()[0].lower() for p in self.products})

    def place_order(self, customer_id: int, cart: dict[int, int], card_number: str = "4242424242424242") -> str:
        r = self.http.post(
            "/api/v1/orders",
            headers={"Authorization": f"Bearer {self.token()}", "Idempotency-Key": str(uuid.uuid4())},
            json={"customer_id": customer_id, "items": [{"product_id": p, "quantity": q} for p, q in cart.items()],
                  "card_number": card_number},
        )
        if r.status_code in (200, 201):
            return r.json()["status"]
        return f"http_{r.status_code}"

    # ---------------------------------------------------------- Kafka
    def click(self, session: dict, event_type: str, product: dict | None = None, **extra) -> None:
        event = {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "event_time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "schema_version": 1,
            "session_id": session["id"],
            "customer_id": session["customer_id"],
            "product_id": product["productId"] if product else None,
            "category": product["category"] if product else None,
            "price_cents": product["priceCents"] if product else None,
            "quantity": extra.get("quantity"),
            "search_query": extra.get("search_query"),
            "device": session["device"],
            "country": session["country"],
        }
        self.producer.produce(TOPIC, key=session["id"].encode(), value=json.dumps(event).encode())
        self.producer.poll(0)
        self.stats["clicks"] += 1

    # ---------------------------------------------------------- une session
    def browse(self, count: int) -> list[dict]:
        """Produits consultés pendant une session, sans doublon : le premier au hasard, puis souvent
        des produits de la même catégorie (un visiteur qui regarde une théière regarde des verres à thé)."""
        seen = [random.choice(self.products)]
        while len(seen) < min(count, len(self.products)):
            same = [p for p in self.products if p["category"] == seen[0]["category"] and p not in seen]
            pool = same if same and random.random() < self.affinity else [p for p in self.products if p not in seen]
            seen.append(random.choice(pool))
        return seen

    def session(self, checkout_rate: float, cards: str = "normal") -> None:
        """cards : normal (Visa de test, payée) | declined (carte refusée) | card_testing (3 cartes refusées de suite).
        Le refus vient de la carte de test, jamais du montant (ADR-012)."""
        customer = random.choice(self.customers)
        device = random.choices(list(DEVICE_MIX), weights=list(DEVICE_MIX.values()))[0]
        s = {"id": uuid.uuid4().hex[:16], "customer_id": customer["id"], "device": device, "country": customer["country"]}
        self.stats["sessions"] += 1
        self.click(s, "page_view")
        if random.random() < 0.3:
            self.click(s, "search", search_query=random.choice(self.search_terms()))
        cart: dict[int, int] = {}
        for product in self.browse(random.randint(1, 4)):
            self.click(s, "product_view", product)
            if random.random() < 0.45:
                qty = 1
                cart[product["productId"]] = cart.get(product["productId"], 0) + qty
                self.click(s, "add_to_cart", product, quantity=qty)
        if not cart:
            return
        if random.random() > checkout_rate:
            self.stats["abandoned"] += 1  # panier laissé : Spark le détectera à la fin de la session
            return
        self.click(s, "checkout_started")
        attempts = 3 if cards == "card_testing" else 1
        method = "4242424242424242" if cards == "normal" else "4000000000009995"
        for _ in range(attempts):  # card testing : le même client réessaie aussitôt avec une autre carte refusée
            status = self.place_order(s["customer_id"], cart, method)
            self.stats["orders"] += 1
            key = {"paid": "paid", "payment_failed": "failed"}.get(status, "refused")
            self.stats[key] += 1
        if status == "paid":
            for pid, qty in cart.items():
                self.click(s, "purchase", next(p for p in self.products if p["productId"] == pid), quantity=qty)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rate", type=float, default=1.0, help="sessions par seconde (défaut 1)")
    parser.add_argument("--minutes", type=float, default=0, help="durée, 0 = sans fin")
    parser.add_argument("--checkout-rate", type=float, default=0.55, help="part des paniers validés")
    parser.add_argument("--spike", action="store_true", help="pic de commandes : 10 sessions/s, 90 %% de paniers validés")
    parser.add_argument("--declined-cards", action="store_true", help="paiements par carte refusée (fonds insuffisants) : échecs en série")
    parser.add_argument("--card-testing", action="store_true", help="chaque client essaie 3 cartes refusées de suite : fraude suspectée")
    parser.add_argument("--affinity", type=float, default=AFFINITY, help="part des produits suivants pris dans la catégorie du premier (0 = au hasard)")
    args = parser.parse_args()
    if args.spike:
        args.rate, args.checkout_rate = 10.0, 0.9

    cards = "card_testing" if args.card_testing else "declined" if args.declined_cards else "normal"
    shop = Storefront()
    shop.affinity = args.affinity
    print(f"catalogue : {len(shop.products)} produits, {len(shop.customers)} clients — {args.rate} session(s)/s — Ctrl+C pour arrêter", flush=True)
    deadline = time.time() + args.minutes * 60 if args.minutes else float("inf")
    pool = ThreadPoolExecutor(max_workers=8)
    last_report = time.time()
    try:
        while time.time() < deadline:
            pool.submit(shop.session, args.checkout_rate, cards)
            time.sleep(random.expovariate(args.rate))
            if time.time() - last_report > 10:
                print(json.dumps(shop.stats), flush=True)
                last_report = time.time()
    except KeyboardInterrupt:
        pass
    finally:
        pool.shutdown(wait=True)
        shop.producer.flush(5)
        print("fin :", json.dumps(shop.stats), flush=True)


if __name__ == "__main__":
    sys.exit(main())

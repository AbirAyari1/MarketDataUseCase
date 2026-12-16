"""Contrôle de cohérence commandes / paiements / stock (job batch « consistency-check »).

Les services n'ont pas de clé étrangère entre eux : ce contrôle vérifie après coup que leurs données racontent
la même histoire. Lecture seule, avec le rôle lake_reader (le seul à lire les trois schémas). Il ne corrige rien.
Exception documentée à la règle « un service ne lit jamais les données d'un autre » : outil d'audit de la
plateforme, pas un service ; il doit lire la source pour vérifier les services eux-mêmes (ADR-009).
Le catalogue (MongoDB, autre service) est, lui, interrogé par son API GraphQL.
Les commandes de moins de 10 minutes sont ignorées : la Saga ou le job de réconciliation peut encore les traiter.

Code de sortie 1 si une anomalie est trouvée (alerte BatchJobFailed).
Usage : .venv\\Scripts\\python db\\check_consistency.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

OLD = "o.created_at < now() - interval '10 minutes'"
PAID = "('paid', 'preparing', 'shipped', 'delivered')"
CHECKS = {
    "commande bloquée en pending":
        f"SELECT o.id FROM orders.orders o WHERE o.status = 'pending' AND {OLD}",
    "client payé mais commande en échec (à rembourser)":
        f"""SELECT o.id FROM orders.orders o JOIN payments.payments p ON p.order_id = o.id
            WHERE p.status = 'succeeded' AND o.status IN ('payment_failed', 'cancelled') AND {OLD}""",
    # L'historique importé est antérieur au premier paiement : il n'a pas de ligne dans payments.
    "commande validée sans paiement réussi":
        f"""SELECT o.id FROM orders.orders o WHERE o.status IN {PAID} AND {OLD}
            AND o.created_at >= (SELECT min(created_at) FROM payments.payments)
            AND NOT EXISTS (SELECT 1 FROM payments.payments p WHERE p.order_id = o.id AND p.status = 'succeeded')""",
    "montant payé différent du total":
        f"""SELECT o.id FROM orders.orders o JOIN payments.payments p ON p.order_id = o.id
            WHERE p.status = 'succeeded' AND (p.amount_cents <> o.total_cents OR p.currency <> o.currency) AND {OLD}""",
    "stock dans un état contraire à la commande":
        f"""SELECT DISTINCT o.id FROM orders.orders o JOIN inventory.reservations r ON r.order_id = o.id
            WHERE {OLD} AND ((o.status IN {PAID} AND r.status <> 'committed')
                          OR (o.status IN ('payment_failed', 'cancelled') AND r.status <> 'released'))""",
    # Remboursement (statut refunded, migration 016) : légitime seulement si la commande n'a pas abouti.
    "paiement remboursé alors que la commande est payée":
        f"""SELECT o.id FROM orders.orders o JOIN payments.payments p ON p.order_id = o.id
            WHERE p.status = 'refunded' AND o.status IN {PAID}""",
    # Pas de clé étrangère entre services : un order_id reçu par Paiement ou Stock doit exister chez Commandes.
    # (Une commande est enregistrée AVANT d'appeler Stock et Paiement : pas de faux positif dû à la Saga en cours.)
    "paiement pour une commande inexistante (paiement n°)":
        """SELECT p.id FROM payments.payments p
            WHERE NOT EXISTS (SELECT 1 FROM orders.orders o WHERE o.id = p.order_id)""",
    "réservation de stock pour une commande inexistante (commande n°)":
        """SELECT DISTINCT r.order_id FROM inventory.reservations r
            WHERE NOT EXISTS (SELECT 1 FROM orders.orders o WHERE o.id = r.order_id)""",
}
STOCK_PRODUCTS = "SELECT DISTINCT product_id FROM inventory.stock ORDER BY 1"


def products_missing_from_catalog(product_ids: list[int]) -> list[int]:
    """product_id du stock absents du catalogue. Le catalogue est dans MongoDB, chez un autre service : on le lui
    demande par son API (jeton du compte technique batch-svc, qui voit aussi les produits archivés)."""
    auth = os.environ.get("AUTH_URL", "http://127.0.0.1:8005")
    catalog = os.environ.get("CATALOG_URL", "http://127.0.0.1:8004")
    token = httpx.post(f"{auth}/v1/auth/service-token", headers={"X-API-Key": os.environ["BATCH_SVC_API_KEY"]}, timeout=5)
    token.raise_for_status()
    headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
    missing: list[int] = []
    for start in range(0, len(product_ids), 100):  # une requête GraphQL avec alias pour 100 produits
        batch = product_ids[start:start + 100]
        query = "{ " + " ".join(f"p{pid}: product(productId: {pid}) {{ productId }}" for pid in batch) + " }"
        response = httpx.post(f"{catalog}/v1/graphql", json={"query": query}, headers=headers, timeout=10)
        body = response.json()
        if response.status_code != 200 or body.get("errors"):
            raise RuntimeError(f"catalogue : HTTP {response.status_code} {body.get('errors')}")
        missing += [pid for pid in batch if body["data"][f"p{pid}"] is None]
    return missing


def main() -> None:
    anomalies = []
    with psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DATABASE"],
                         user="lake_reader", password=os.environ["LAKE_DB_PASSWORD"]) as conn:
        for label, query in CHECKS.items():
            ids = sorted(row[0] for row in conn.execute(query))
            print(f"{'ANOMALIE' if ids else 'OK':8} {label} : {len(ids)} {ids[:20] if ids else ''}")
            if ids:
                anomalies.append(f"{label} ({len(ids)})")
        stock_products = [row[0] for row in conn.execute(STOCK_PRODUCTS)]
    label = "stock pour un produit absent du catalogue (produit n°)"
    try:
        ids = products_missing_from_catalog(stock_products)
        print(f"{'ANOMALIE' if ids else 'OK':8} {label} : {len(ids)} {ids[:20] if ids else ''}")
    except (httpx.HTTPError, RuntimeError, KeyError) as exc:  # contrôle non fait = échec visible, pas un faux « OK »
        ids = ["non vérifié"]
        print(f"ERREUR   {label} : catalogue injoignable ({exc})")
    if ids:
        anomalies.append(f"{label} ({len(ids)})")
    if anomalies:
        print("ANOMALIES : " + " ; ".join(anomalies), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

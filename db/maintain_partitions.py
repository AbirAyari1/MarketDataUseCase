"""Maintenance des partitions mensuelles de orders.orders (job batch « partition-maintenance »).

Appelle orders.ensure_partitions (migration 005, idempotente) pour que le mois courant et les 3 suivants
existent AVANT l'arrivée des commandes : sinon elles tomberaient dans la partition par défaut, qui doit
rester vide (une partition par défaut remplie empêche de créer ensuite la partition du mois).
Connexion avec le rôle du service Commandes (orders_svc), qui a le droit EXECUTE sur la fonction.

Code de sortie 1 si la partition par défaut contient des lignes (à corriger : alerte du job).
Usage : .venv\\Scripts\\python db\\maintain_partitions.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
MONTHS_AHEAD = 4  # mois courant + 3


def main() -> None:
    with psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=os.environ["PG_DATABASE"],
                         user=os.environ.get("ORDERS_DB_USER", "orders_svc"), password=os.environ["ORDERS_DB_PASSWORD"],
                         autocommit=True) as conn:
        created = conn.execute("SELECT orders.ensure_partitions(date_trunc('month', now())::date, %s)", (MONTHS_AHEAD,)).fetchone()[0]
        last = conn.execute("""
            SELECT max(c.relname) FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
            WHERE i.inhparent = 'orders.orders'::regclass AND c.relname ~ '^orders_[0-9]{4}_[0-9]{2}$'""").fetchone()[0]
        in_default = conn.execute("SELECT count(*) FROM orders.orders_default").fetchone()[0]
    print(f"partitions créées : {created} ; dernière partition : {last} ; lignes dans la partition par défaut : {in_default}")
    if in_default:
        print("ANOMALIE : des commandes sont dans la partition par défaut", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

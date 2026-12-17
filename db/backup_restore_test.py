"""Sauvegarde puis restauration TESTÉE (volet 1).

1. Sauvegarde PostgreSQL (pg_dump, format custom compressé) + MongoDB catalog (export JSON étendu)
2. Restauration dans une base jetable `market_restore_test` (pg_restore) et une base Mongo `market_restore_test`
3. Vérification : même nombre de lignes / documents, table par table, et mêmes sommes de contrôle
4. Suppression des bases de test. Le rapport est écrit dans docs/backup-restore-report.md

Stratégie de production (voir ADR-001) : pg_dump quotidien + archivage WAL (PITR), mongodump quotidien,
rétention 7 jours / 4 semaines / 12 mois, copie hors site. Ce script prouve que la sauvegarde se restaure.

Usage : .venv\\Scripts\\python db\\backup_restore_test.py
"""
from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

import psycopg
from bson import json_util
from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
PG_BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
BACKUPS = ROOT / "backups"
TEST_DB = "market_restore_test"

TABLES = [
    "orders.customers", "orders.orders", "orders.order_items", "orders.idempotency_keys", "orders.outbox", "orders.saga_compensations",
    "inventory.warehouses", "inventory.stock", "inventory.reservations", "inventory.outbox",
    "payments.payments", "payments.test_cards", "auth.users", "auth.roles", "auth.user_roles",
    "analytics.order_metrics", "analytics.click_metrics", "analytics.alerts", "analytics.stock_state", "batch.job_runs",
]
# Somme de contrôle : détecte une restauration incomplète ou altérée (pas seulement un compte)
CHECKSUMS = {
    "orders.orders": "SELECT coalesce(sum(total_cents), 0) FROM orders.orders",
    "orders.order_items": "SELECT coalesce(sum(quantity * unit_price_cents), 0) FROM orders.order_items",
    "inventory.stock": "SELECT coalesce(sum(quantity * 1000 + reserved), 0) FROM inventory.stock",
}


def env_pg() -> dict:
    return {**os.environ, "PGPASSWORD": os.environ["PG_ADMIN_PASSWORD"], "PGCLIENTENCODING": "UTF8"}


def pg_args() -> list[str]:
    return ["-h", os.environ["PG_HOST"], "-p", os.environ["PG_PORT"], "-U", os.environ["PG_ADMIN_USER"]]


def connect(db: str) -> psycopg.Connection:
    return psycopg.connect(host=os.environ["PG_HOST"], port=os.environ["PG_PORT"], dbname=db,
                           user=os.environ["PG_ADMIN_USER"], password=os.environ["PG_ADMIN_PASSWORD"], autocommit=True)


def stats(db: str) -> dict[str, tuple[int, int | None]]:
    with connect(db) as conn:
        return {t: (conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0],
                    conn.execute(CHECKSUMS[t]).fetchone()[0] if t in CHECKSUMS else None) for t in TABLES}


def main() -> None:
    BACKUPS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    source_db = os.environ["PG_DATABASE"]
    dump = BACKUPS / f"market-{stamp}.dump"
    lines = [f"# Test de sauvegarde et restauration — {datetime.now():%d/%m/%Y %H:%M}", ""]

    # ------------------------------------------------------------ 1. sauvegarde
    t0 = time.perf_counter()
    subprocess.run([str(PG_BIN / "pg_dump.exe"), *pg_args(), "-d", source_db, "-Fc", "-Z", "6", "-f", str(dump)], check=True, env=env_pg())
    t_dump = time.perf_counter() - t0
    before = stats(source_db)  # mesuré juste après le dump (le simulateur doit être arrêté pour un test exact)

    mongo = MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"))
    mdb = mongo[os.environ.get("MONGO_DATABASE", "market")]
    mongo_file = BACKUPS / f"catalog-{stamp}.json"
    docs = list(mdb.catalog.find())
    mongo_file.write_text(json_util.dumps(docs), encoding="utf-8")
    lines += [f"Sauvegarde PostgreSQL : `{dump.name}` ({dump.stat().st_size / 1e6:.1f} Mo, {t_dump:.1f} s)",
              f"Sauvegarde MongoDB : `{mongo_file.name}` ({len(docs)} documents)", ""]

    # ------------------------------------------------------------ 2. restauration
    with connect("postgres") as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}"')
        conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    t0 = time.perf_counter()
    # --no-owner/--no-acl : la base de test n'a pas besoin des droits des rôles de service
    subprocess.run([str(PG_BIN / "pg_restore.exe"), *pg_args(), "-d", TEST_DB, "--no-owner", "--no-acl", "-j", "4", str(dump)],
                   check=True, env=env_pg())
    t_restore = time.perf_counter() - t0
    after = stats(TEST_DB)

    mtest = mongo[TEST_DB]
    mtest.catalog.drop()
    restored = json_util.loads(mongo_file.read_text(encoding="utf-8"))
    if restored:
        mtest.catalog.insert_many(restored)
    mongo_ok = mtest.catalog.count_documents({}) == len(docs) and sorted(d["product_id"] for d in mtest.catalog.find()) == sorted(d["product_id"] for d in docs)

    # ------------------------------------------------------------ 3. vérification
    lines += [f"Restauration dans `{TEST_DB}` : {t_restore:.1f} s", "", "| Table | Lignes source | Lignes restaurées | Contrôle | Résultat |", "|---|---|---|---|---|"]
    ok_all = True
    for t in TABLES:
        (n1, c1), (n2, c2) = before[t], after[t]
        ok = n1 == n2 and c1 == c2
        ok_all &= ok
        lines.append(f"| `{t}` | {n1} | {n2} | {'somme ' + ('identique' if c1 == c2 else 'DIFFÉRENTE') if c1 is not None else '—'} | {'OK' if ok else 'ÉCART'} |")
    lines.append(f"| `mongodb catalog` | {len(docs)} | {mtest.catalog.count_documents({})} | product_id identiques | {'OK' if mongo_ok else 'ÉCART'} |")
    ok_all &= mongo_ok

    # ------------------------------------------------------------ 4. nettoyage
    mongo.drop_database(TEST_DB)
    with connect("postgres") as conn:
        conn.execute(f'DROP DATABASE "{TEST_DB}" WITH (FORCE)')
    lines += ["", f"**Résultat : {'restauration complète et identique' if ok_all else 'ÉCARTS DÉTECTÉS'}.** Bases de test supprimées."]
    report = ROOT / "docs" / "backup-restore-report.md"
    report.parent.mkdir(exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    raise SystemExit(0 if ok_all else 1)


if __name__ == "__main__":
    main()

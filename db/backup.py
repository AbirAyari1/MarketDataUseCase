"""Sauvegarde quotidienne (job batch « backup », lancé par le moteur batch) : PostgreSQL + catalogue MongoDB.

- PostgreSQL : pg_dump format custom compressé  → backups/market-auto-<date>.dump
- MongoDB    : export JSON étendu du catalogue  → backups/catalog-auto-<date>.json
- Rétention  : les BACKUP_KEEP (7 par défaut) dernières sauvegardes automatiques ; les sauvegardes manuelles
  (market-<date>.dump, market_before_*.dump…) ne sont jamais supprimées.
- Contrôle   : un dump vide ou illisible fait échouer le job (pg_restore --list doit le relire).
La restauration elle-même est testée par db/backup_restore_test.py (rapport docs/backup-restore-report.md).

Usage : .venv\\Scripts\\python db\\backup.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from bson import json_util
from pymongo import MongoClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup_restore_test import BACKUPS, PG_BIN, env_pg, pg_args  # noqa: E402  (mêmes réglages que le test)

KEEP = int(os.environ.get("BACKUP_KEEP", "7"))


def prune(pattern: str) -> list[str]:
    files = sorted(BACKUPS.glob(pattern), key=lambda p: p.name, reverse=True)
    removed = []
    for old in files[KEEP:]:
        old.unlink()
        removed.append(old.name)
    return removed


def main() -> None:
    BACKUPS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    dump = BACKUPS / f"market-auto-{stamp}.dump"
    t0 = time.perf_counter()
    subprocess.run([str(PG_BIN / "pg_dump.exe"), *pg_args(), "-d", os.environ["PG_DATABASE"], "-Fc", "-Z", "6", "-f", str(dump)],
                   check=True, env=env_pg())
    listing = subprocess.run([str(PG_BIN / "pg_restore.exe"), "--list", str(dump)], check=True, capture_output=True, text=True, env=env_pg())
    entries = sum(1 for line in listing.stdout.splitlines() if line and not line.startswith(";"))
    if entries == 0:
        raise SystemExit(f"sauvegarde vide : {dump.name}")
    print(f"PostgreSQL : {dump.name} ({dump.stat().st_size / 1e6:.1f} Mo, {entries} objets, {time.perf_counter() - t0:.1f} s)")

    mongo = MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"), serverSelectionTimeoutMS=5000)
    docs = list(mongo[os.environ.get("MONGO_DATABASE", "market")].catalog.find())
    if not docs:
        raise SystemExit("catalogue MongoDB vide : sauvegarde refusée")
    mongo_file = BACKUPS / f"catalog-auto-{stamp}.json"
    mongo_file.write_text(json_util.dumps(docs), encoding="utf-8")
    print(f"MongoDB    : {mongo_file.name} ({len(docs)} documents)")

    removed = prune("market-auto-*.dump") + prune("catalog-auto-*.json")
    print(f"Rétention  : {KEEP} dernières sauvegardes automatiques gardées ; supprimées : {', '.join(removed) or 'aucune'}")


if __name__ == "__main__":
    main()

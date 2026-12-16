"""Passage du catalogue en euros (décision du 06/12/2026 : la boutique vend en EUR).

1. Sauvegarde de la collection catalog (backups/catalog-before-eur-<horodatage>.json, JSON étendu MongoDB).
2. Conversion des produits encore en TND au taux fixe TND_PER_EUR, arrondie à un prix de vente « ,90 ».

Idempotent : un produit déjà en EUR n'est pas touché. Les commandes passées gardent leur devise d'origine
(une commande est un fait comptable : on ne réécrit pas l'historique).

Usage : .venv\\Scripts\\python db\\catalog_to_eur.py [--dry-run]
"""
from __future__ import annotations

import argparse
import math
import os
from datetime import datetime
from pathlib import Path

from bson import json_util
from dotenv import load_dotenv
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

TND_PER_EUR = 3.40  # taux fixe retenu pour la conversion (ordre de grandeur 2026)


def retail_price_cents(tnd_cents: int) -> int:
    """65,00 TND → 19,12 € → 18,90 € : euro entier le plus proche, moins 10 centimes (minimum 1,90 €)."""
    euros = tnd_cents / 100 / TND_PER_EUR
    return max(190, math.floor(euros + 0.5) * 100 - 10)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="affiche les nouveaux prix sans rien écrire")
    args = parser.parse_args()

    db = MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"))[os.environ.get("MONGO_DATABASE", "market")]
    todo = list(db.catalog.find({"currency": {"$ne": "EUR"}}))
    print(f"{len(todo)} produit(s) à convertir")
    if not todo:
        return

    if not args.dry_run:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = ROOT / "backups" / f"catalog-before-eur-{stamp}.json"
        backup.write_text(json_util.dumps(list(db.catalog.find())), encoding="utf-8")
        print(f"sauvegarde : {backup.relative_to(ROOT)}")

    for doc in todo:
        new = retail_price_cents(doc["price_cents"])
        print(f"  #{doc['product_id']:>3} {doc['name'][:40]:<40} {doc['price_cents'] / 100:>8.2f} TND → {new / 100:>7.2f} EUR")
        if not args.dry_run:
            db.catalog.update_one(
                {"_id": doc["_id"], "currency": {"$ne": "EUR"}},
                {"$set": {"price_cents": new, "currency": "EUR", "indexed_at": datetime.now()}},
            )


if __name__ == "__main__":
    main()

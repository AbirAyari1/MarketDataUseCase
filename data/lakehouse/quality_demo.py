"""Démonstration du contrôle qualité : des lignes de stock fausses sont rejetées et partent en quarantaine.

Le pipeline réel ne rejette rien aujourd'hui (100 % de lignes valides) : pour montrer le mécanisme, ce script
reprend l'état du stock de la zone curated, y glisse 3 lignes fausses, et les passe dans LA MÊME fonction
de contrôle que le pipeline (quality.check, mêmes règles que curated/stock_state) :

  1. quantité négative                    → quantity_positive (et reserved_coherent)
  2. plus de réservé que de stock         → reserved_coherent
  3. entrepôt de capacité 0               → capacity_positive

Les lignes rejetées sont ajoutées à quarantine/stock_state avec la liste des règles violées, marquées
_batch_id = « demo-qualite-… » (on les distingue des rejets réels). La zone curated n'est PAS modifiée.

Usage : .venv\\Scripts\\python data\\lakehouse\\quality_demo.py [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from spark_common import LAKE, spark_session  # noqa: E402

logging.basicConfig(level=logging.WARNING)

# Mêmes règles que stage_curated (pipeline.py) pour curated/stock_state
RULES = {
    "quantity_positive": "quantity >= 0",
    "reserved_coherent": "reserved >= 0 AND reserved <= quantity",
    "capacity_positive": "capacity_units > 0",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="afficher sans écrire en quarantaine")
    args = parser.parse_args()

    spark = spark_session("mit-quality-demo", memory="1g")
    from pyspark.sql import functions as F  # noqa: PLC0415

    from quality import check  # noqa: PLC0415

    batch = "demo-qualite-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    good = spark.read.format("delta").load(f"{LAKE}/curated/stock_state")
    sample = good.orderBy("product_id", "warehouse_id").limit(3).collect()
    if len(sample) < 3:
        raise SystemExit("curated/stock_state a moins de 3 lignes : lancer d'abord data/lakehouse/pipeline.py")

    def bad(row, n, **changes):
        d = row.asDict()
        d.update(changes, event_id=f"{batch}-{n}", product_id=900000 + n)  # produit fictif : aucune collision
        return d

    broken = spark.createDataFrame(
        [
            bad(sample[0], 1, quantity=-4, reserved=0),
            bad(sample[1], 2, reserved=sample[1]["quantity"] + 5),
            bad(sample[2], 3, capacity_units=0),
        ],
        good.schema,
    )
    lot = good.unionByName(broken)

    valid, rejected, result = check(lot, "stock_state", RULES, ["product_id", "warehouse_id"])
    print(f"\n=== Lot contrôlé : {result.total} lignes = {good.count()} réelles + 3 fausses")
    print(f"  valides : {result.valid}   rejetées : {result.rejected}   taux de réussite : {result.pass_rate} %")
    print("  échecs par règle :", {k: v for k, v in result.failures_by_rule.items() if v})

    print("\n=== Lignes rejetées (motif dans _failed_rules)")
    rejected.select("product_id", "warehouse_name", "quantity", "reserved", "capacity_units", "_failed_rules").show(truncate=False)

    if args.dry_run:
        print("--dry-run : rien n'est écrit.")
    else:
        location = f"{LAKE}/quarantine/stock_state"
        (rejected.withColumn("_batch_id", F.lit(batch))
         .write.format("delta").mode("append").option("mergeSchema", "true").save(location))
        print(f"=== Écrit dans {location} (_batch_id = {batch})")
        spark.read.format("delta").load(location).where(F.col("_batch_id") == batch) \
            .select("product_id", "_failed_rules", "_rejected_at", "_batch_id").show(truncate=False)
    spark.stop()


if __name__ == "__main__":
    main()

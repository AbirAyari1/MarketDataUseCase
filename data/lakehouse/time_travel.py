"""Démonstration Delta Lake : historique, lecture d'une version ancienne, retour arrière.

Scénario (table curated/orders) :
  1. afficher l'historique des versions (chaque exécution du pipeline crée une version)
  2. lire la version 0 et la version courante : on voit l'évolution
  3. simuler une erreur : écraser la table avec des données fausses (une écriture « à moitié » est impossible :
     soit la transaction Delta réussit entièrement, soit elle n'existe pas)
  4. RESTORE à la version d'avant l'erreur

Usage : .venv\\Scripts\\python data\\lakehouse\\time_travel.py [--table curated/orders]
        --table consumption/warehouse_fill   (volet logistique : taux de remplissage faussé à 999 %)
        --table curated/stock_state          (quantités négatives)
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spark_common import LAKE, spark_session  # noqa: E402

logging.basicConfig(level=logging.WARNING)
# Console Windows (cp1252) : sans cela, un caractère non représentable fait planter la démo en plein milieu.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Colonne faussée par l'« erreur » simulée, selon la table : la première présente l'emporte.
CORRUPT = [("total_cents", -1), ("fill_rate", 999.0), ("quantity", -1)]
# Colonnes affichées à chaque étape (celles qui existent dans la table)
SHOWN = ["warehouse_name", "order_id", "product_id", "used_units", "capacity_units", "fill_rate", "status",
         "quantity", "reserved", "total_cents"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--table", default="curated/orders")
    parser.add_argument("--pause", action="store_true", help="attendre Entrée entre les étapes (présentation)")
    args = parser.parse_args()

    def step() -> None:
        if args.pause:
            input("\n  [Entrée pour continuer]")
    location = f"{LAKE}/{args.table}"

    spark = spark_session("mit-time-travel", memory="1g")
    from delta.tables import DeltaTable  # noqa: PLC0415
    from pyspark.sql import functions as F  # noqa: PLC0415

    table = DeltaTable.forPath(spark, location)
    print(f"\n=== 1. Historique de {args.table}")
    table.history().select("version", "timestamp", "operation", F.col("operationMetrics.numOutputRows").alias("rows")).orderBy("version").show(truncate=False)

    current = table.history(1).collect()[0]["version"]
    step()
    print("=== 2. Lecture de versions différentes (time travel)")
    # Delta refuse de remonter au-delà de delta.deletedFileRetentionDuration (7 jours par défaut) : passé ce
    # délai, VACUUM peut avoir effacé les fichiers. On lit la plus ancienne version encore garantie.
    oldest = None
    for v in sorted(r["version"] for r in table.history().select("version").collect()):
        try:
            n = spark.read.format("delta").option("versionAsOf", v).load(location).count()
        except Exception as exc:  # noqa: BLE001
            if "RETENTION" not in str(exc):
                raise
            continue
        oldest = v
        if v:
            print(f"  versions 0 à {v - 1} : au-delà de la rétention de 7 jours, plus lisibles (fichiers effaçables par VACUUM)")
        print(f"  version {v:>3} : {n:>7} lignes  (plus ancienne version lisible)")
        break
    if oldest != current:
        print(f"  version {current:>3} : {spark.read.format('delta').option('versionAsOf', current).load(location).count():>7} lignes  (version courante)")

    good_version = current
    columns = spark.read.format("delta").load(location).columns
    shown = [c for c in SHOWN if c in columns] or columns[:6]

    def show(df, title: str) -> None:
        print(f"  {title}")
        df.select(*shown).orderBy(shown[0]).show(5, truncate=False)

    show(spark.read.format("delta").load(location), f"contenu actuel (version {current}) :")
    step()
    column, bad = next(((c, v) for c, v in CORRUPT if c in columns), (None, None))
    if column is None:
        raise SystemExit(f"aucune colonne à fausser dans {args.table} ({', '.join(c for c, _ in CORRUPT)})")
    print(f"\n=== 3. Erreur simulée : la table est écrasée par un lot erroné ({column} = {bad})")
    broken = spark.read.format("delta").load(location).limit(10).withColumn(column, F.lit(bad))
    broken.write.format("delta").mode("overwrite").save(location)
    restored_ok = False
    try:
        print(f"  version {good_version + 1} : {spark.read.format('delta').load(location).count()} lignes, {column} = {bad}  <- données fausses")
        show(spark.read.format("delta").load(location), "contenu après l'erreur :")
        step()
        print(f"=== 3b. Time travel : la version {good_version} reste lisible telle quelle (versionAsOf)")
        show(spark.read.format("delta").option("versionAsOf", good_version).load(location), f"lecture de la version {good_version} :")
        step()

        print(f"\n=== 4. RESTORE à la version {good_version}")
        DeltaTable.forPath(spark, location).restoreToVersion(good_version)
        restored_ok = True
    finally:
        if not restored_ok:  # interruption (Ctrl+C, erreur) : on ne laisse jamais la table fausse
            DeltaTable.forPath(spark, location).restoreToVersion(good_version)
            print(f"  [interrompu] table remise à la version {good_version}")
    restored = spark.read.format("delta").load(location)
    print(f"  table restaurée : {restored.count()} lignes, lignes avec {column} = {bad} : {restored.where(F.col(column) == bad).count()}")
    show(restored, "contenu après RESTORE :")
    DeltaTable.forPath(spark, location).history(3).select("version", "operation").show(truncate=False)
    spark.stop()


if __name__ == "__main__":
    main()

"""Job Spark Structured Streaming de la plateforme Qallaline.

Lit les 3 topics Kafka et lance plusieurs requêtes de streaming, chacune avec son checkpoint :

  raw_<topic>       Kafka → Delta (zone raw du Data Lake, s3a://lakehouse/raw/...)    exactly-once (sink Delta)
  order_metrics     commandes par fenêtre de 1 min, watermark 2 min, dédoublonnage    → analytics.order_metrics + alertes de pic
  payment_failures  chaque paiement refusé ; carte signalée volée                      → alerte ; fraude suspectée
  card_testing      refus par client, fenêtres glissantes 5 min (≥ 3 refus)            → fraude suspectée (ADR-012)
  click_metrics     trafic par fenêtre de 1 min                                        → analytics.click_metrics
  abandoned_carts   fenêtre de session par session_id (inactivité = ABANDON_GAP)       → alerte panier abandonné
  stock             dernier état par (produit, entrepôt), taux de remplissage          → analytics.stock_state + alertes

Reprise après panne : arrêter le job (Ctrl+C ou kill) puis le relancer. Chaque requête repart de son
checkpoint (offsets Kafka + état des fenêtres) : aucun événement n'est perdu, et les écritures idempotentes
empêchent tout doublon dans les résultats.

Usage : .venv\\Scripts\\python data\\streaming\\stream_job.py [--reset]
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from spark_common import CHECKPOINTS, LAKE, spark_session  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("py4j").setLevel(logging.WARNING)  # le pont Python↔JVM journalise chaque appel
log = logging.getLogger("streaming")

# Alertes « en direct » : Kafka est consulté toutes les 200 ms. Sans nouveau message, aucun micro-batch n'est lancé ;
# si un lot dure plus longtemps, le suivant part aussitôt.
TRIGGER = os.environ.get("STREAM_TRIGGER", "200 milliseconds")
WATERMARK = os.environ.get("STREAM_WATERMARK", "2 minutes")
# Clics : envoyés en direct par le navigateur, quasi jamais en retard. Un watermark court ferme plus tôt les
# sessions (panier abandonné : alerte ≈ ABANDON_GAP + CLICK_WATERMARK après le dernier clic, au lieu de gap + 2 min).
CLICK_WATERMARK = os.environ.get("CLICK_WATERMARK", "30 seconds")
ABANDON_GAP = os.environ.get("ABANDON_GAP", "2 minutes")  # 30 min en production, court pour la démo


def kafka_stream(spark, topic: str, max_offsets: int = 5000, starting_offsets: str = "earliest"):
    """starting_offsets ne compte qu'au tout premier démarrage d'une requête : ensuite, son checkpoint décide."""
    return (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", os.environ.get("KAFKA_BOOTSTRAP", "127.0.0.1:9092"))
        .option("subscribe", topic)
        .option("startingOffsets", starting_offsets)
        .option("maxOffsetsPerTrigger", max_offsets)
        .option("failOnDataLoss", "false")  # rétention courte en dev : on préfère continuer
        .load()
    )


def parsed(spark, topic: str, schema, starting_offsets: str = "earliest"):
    from pyspark.sql import functions as F  # noqa: PLC0415

    raw = kafka_stream(spark, topic, starting_offsets=starting_offsets)
    return raw.select(F.from_json(F.col("value").cast("string"), schema).alias("e")).select("e.*").where(F.col("event_id").isNotNull())


def start_queries(spark):
    from pyspark.sql import functions as F  # noqa: PLC0415

    import sinks  # noqa: PLC0415
    from schemas import CLICK_EVENT, ORDER_EVENT, STOCK_EVENT, TOPICS  # noqa: PLC0415

    def checkpoint(name: str) -> str:
        return str(CHECKPOINTS / name).replace("\\", "/")

    queries = []

    # 1) Ingestion brute vers le Data Lake (zone raw), une table Delta par topic
    for topic in TOPICS:
        table = topic.replace("-", "_")
        raw = kafka_stream(spark, topic).select(
            F.col("key").cast("string").alias("key"),
            F.col("value").cast("string").alias("value"),
            "topic", "partition", "offset",
            F.col("timestamp").alias("kafka_timestamp"),
            F.current_timestamp().alias("ingested_at"),
            F.to_date("timestamp").alias("ingest_date"),
        )
        queries.append(
            raw.writeStream.format("delta").queryName(f"raw_{table}")
            .option("checkpointLocation", checkpoint(f"raw_{table}"))
            .partitionBy("ingest_date")
            .trigger(processingTime="30 seconds")
            .start(f"{LAKE}/raw/{table}")
        )

    # 2) Commandes par fenêtre d'une minute (dédoublonnage par event_id dans la limite du watermark)
    orders = parsed(spark, "order-events", ORDER_EVENT).withWatermark("event_time", WATERMARK).dropDuplicatesWithinWatermark(["event_id"])
    order_metrics = (
        orders.groupBy(F.window("event_time", "1 minute"))
        .agg(
            F.sum(F.when(F.col("event_type") == "order_created", 1).otherwise(0)).alias("orders_created"),
            F.sum(F.when(F.col("event_type") == "order_paid", 1).otherwise(0)).alias("orders_paid"),
            F.sum(F.when(F.col("event_type") == "order_payment_failed", 1).otherwise(0)).alias("orders_failed"),
            F.sum(F.when(F.col("event_type") == "order_paid", F.col("total_cents")).otherwise(0)).alias("revenue_cents"),
        )
        .select(F.col("window.start").alias("window_start"), F.col("window.end").alias("window_end"), "*")
        .drop("window")
    )
    queries.append(
        order_metrics.writeStream.outputMode("update").queryName("order_metrics")
        .foreachBatch(sinks.write_order_metrics)
        .option("checkpointLocation", checkpoint("order_metrics"))
        .trigger(processingTime=TRIGGER).start()
    )

    # 3) Chaque paiement refusé → alerte (sans état)
    failures = parsed(spark, "order-events", ORDER_EVENT).where(F.col("event_type") == "order_payment_failed")
    queries.append(
        failures.writeStream.queryName("payment_failures").foreachBatch(sinks.write_payment_failures)
        .option("checkpointLocation", checkpoint("payment_failures"))
        .trigger(processingTime=TRIGGER).start()
    )

    # 3b) Fraude « card testing » : refus de paiement PAR CLIENT, fenêtres glissantes de 5 min (pas d'1 min).
    # Requête ajoutée après coup (ADR-012) : à son premier démarrage elle part de la fin du topic (latest), sinon
    # elle relirait tout l'historique et signalerait comme fraudes des refus anciens. Ensuite, son checkpoint décide.
    window_min = os.environ.get("FRAUD_CARD_TESTING_WINDOW_MIN", "5")
    card_failures = (
        parsed(spark, "order-events", ORDER_EVENT, starting_offsets="latest")
        .where(F.col("event_type") == "order_payment_failed")
        .withWatermark("event_time", WATERMARK)
        .dropDuplicatesWithinWatermark(["event_id"])
    )
    card_testing = (
        card_failures.groupBy(F.window("event_time", f"{window_min} minutes", "1 minute"), "customer_id")
        .agg(F.count("*").alias("failures"), F.max("event_time").alias("last_failure"))
        .select(F.col("window.start").alias("window_start"), "customer_id", "failures", "last_failure")
    )
    queries.append(
        card_testing.writeStream.outputMode("update").queryName("card_testing")
        .foreachBatch(sinks.write_card_testing)
        .option("checkpointLocation", checkpoint("card_testing"))
        .trigger(processingTime=TRIGGER).start()
    )

    # 4) Trafic par minute
    clicks = parsed(spark, "clickstream-events", CLICK_EVENT).withWatermark("event_time", CLICK_WATERMARK)
    click_metrics = (
        clicks.groupBy(F.window("event_time", "1 minute"))
        .agg(
            F.count("*").alias("events"),
            F.approx_count_distinct("session_id").alias("sessions"),
            F.sum(F.when(F.col("event_type") == "add_to_cart", 1).otherwise(0)).alias("add_to_cart"),
            F.sum(F.when(F.col("event_type") == "checkout_started", 1).otherwise(0)).alias("checkouts"),
        )
        .select(F.col("window.start").alias("window_start"), F.col("window.end").alias("window_end"), "*")
        .drop("window")
    )
    queries.append(
        click_metrics.writeStream.outputMode("update").queryName("click_metrics")
        .foreachBatch(sinks.write_click_metrics)
        .option("checkpointLocation", checkpoint("click_metrics"))
        .trigger(processingTime=TRIGGER).start()
    )

    # 5) Paniers abandonnés : fenêtre de session (se ferme après ABANDON_GAP d'inactivité)
    # Contenu du panier = ajouts − retraits (la boutique envoie remove_from_cart, ADR-011) : un panier vidé à la main
    # n'est pas « abandonné ». Le signe est dans la valeur sommée, pas dans une colonne de plus : l'état garde la
    # même forme (une somme d'entiers par colonne), le checkpoint existant reste valable.
    signed_qty = (F.when(F.col("event_type") == "add_to_cart", F.col("quantity"))
                  .when(F.col("event_type") == "remove_from_cart", -F.col("quantity"))
                  .otherwise(0))
    sessions = (
        clicks.groupBy(F.session_window("event_time", ABANDON_GAP), "session_id")
        .agg(
            F.max("customer_id").alias("customer_id"),
            F.sum(signed_qty).alias("cart_items"),
            F.sum(F.coalesce(F.col("price_cents"), F.lit(0)) * signed_qty).alias("cart_value_cents"),
            F.max(F.when(F.col("event_type").isin("checkout_started", "purchase"), 1).otherwise(0)).alias("checked_out"),
        )
        .where((F.col("cart_items") > 0) & (F.col("checked_out") == 0))
        .select("session_id", "customer_id", "cart_items", "cart_value_cents",
                F.col("session_window.start").alias("session_start"), F.col("session_window.end").alias("session_end"))
    )
    queries.append(
        sessions.writeStream.outputMode("append").queryName("abandoned_carts")
        .foreachBatch(sinks.write_abandoned_carts)
        .option("checkpointLocation", checkpoint("abandoned_carts"))
        .trigger(processingTime=TRIGGER).start()
    )

    # 6) Stock et entrepôts (dernier état par ligne, calculé dans le sink)
    stock = parsed(spark, "stock-events", STOCK_EVENT)
    queries.append(
        stock.writeStream.queryName("stock").foreachBatch(sinks.write_stock)
        .option("checkpointLocation", checkpoint("stock"))
        .trigger(processingTime=TRIGGER).start()
    )
    return queries


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="efface les checkpoints (relit tout Kafka depuis le début)")
    args = parser.parse_args()
    if args.reset and CHECKPOINTS.exists():
        shutil.rmtree(CHECKPOINTS)
        log.warning("checkpoints effacés")
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)

    # 9 requêtes en parallèle : avec 4 cœurs elles s'attendent les unes les autres.
    spark = spark_session("mit-streaming", shuffle_partitions=4, memory="2g", cores=min(8, os.cpu_count() or 4))
    # Par défaut Delta relit l'état de chaque table en 50 tâches, qui prennent la place des alertes.
    spark.conf.set("spark.databricks.delta.snapshotPartitions", "4")
    import monitoring  # noqa: PLC0415

    monitoring.start(spark, int(os.environ.get("STREAM_METRICS_PORT", "8010")))
    queries = start_queries(spark)
    log.info("%s requêtes de streaming lancées : %s", len(queries), ", ".join(q.name for q in queries))
    try:
        spark.streams.awaitAnyTermination()
    except KeyboardInterrupt:
        log.info("arrêt demandé")
    finally:
        for q in spark.streams.active:
            q.stop()
        spark.stop()


if __name__ == "__main__":
    main()

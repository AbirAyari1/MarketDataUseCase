"""Pipeline batch du Lakehouse : raw → staging → curated → consumption, sur S3 (SeaweedFS) en Delta Lake.

Étapes (chaque zone n'est construite qu'après le chargement complet de la précédente) :
  1. raw          extraction PostgreSQL (JDBC, rôle lake_reader) et MongoDB → Delta append-only (+ _batch_id)
  2. staging      typage, dédoublonnage, pseudonymisation de l'email (SHA-256 + sel), suppression du nom
  3. curated      règles qualité ; lignes rejetées → quarantine/ ; rapport qualité JSON
  4. consumption  agrégats métier
  5. catalogue    version Delta, lignes, schéma, date de mise à jour de chaque table → _catalog/catalog.json + docs

Usage : .venv\\Scripts\\python data\\lakehouse\\pipeline.py [--only raw|staging|curated|consumption|catalog]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "streaming"))

from spark_common import LAKE, ROOT, spark_session  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("lakehouse")

BATCH_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]


def path(zone: str, table: str) -> str:
    return f"{LAKE}/{zone}/{table}"


def write_delta(df, zone: str, table: str, mode: str = "overwrite", partition_by: list[str] | None = None) -> None:
    writer = df.write.format("delta").mode(mode)
    if mode == "overwrite":
        writer = writer.option("overwriteSchema", "true")
    else:
        # Zone raw (append) : une colonne ajoutée à la source (ex. customers.user_id, migration 007)
        # est acceptée ; les lots précédents la lisent à NULL. Une colonne retirée ou retypée échoue toujours.
        writer = writer.option("mergeSchema", "true")
    if partition_by:
        writer = writer.partitionBy(*partition_by)
    writer.save(path(zone, table))
    log.info("%-12s %-28s écrit (%s)", zone, table, mode)


def read_delta(spark, zone: str, table: str):
    return spark.read.format("delta").load(path(zone, table))


# =============================================================== 1. RAW
def jdbc(spark, table: str):
    url = f"jdbc:postgresql://{os.environ['PG_HOST']}:{os.environ['PG_PORT']}/{os.environ['PG_DATABASE']}"
    return (
        spark.read.format("jdbc")
        .option("url", url)
        .option("dbtable", table)
        .option("user", "lake_reader")
        .option("password", os.environ["LAKE_DB_PASSWORD"])
        .option("driver", "org.postgresql.Driver")
        .option("fetchsize", 5000)
        .load()
    )


def stage_raw(spark) -> None:
    from pyspark.sql import functions as F  # noqa: PLC0415

    def meta(df, source):
        return (
            df.withColumn("_source", F.lit(source))
            .withColumn("_ingested_at", F.current_timestamp())
            .withColumn("_batch_id", F.lit(BATCH_ID))
            .withColumn("_ingest_date", F.current_date())
        )

    # Coupure commune : sans elle, une commande créée entre la lecture de orders et celle de order_items
    # donne des lignes orphelines (constaté au 1er run : 10 lignes en quarantaine).
    cutoff = datetime.now(timezone.utc).isoformat()
    log.info("extraction PostgreSQL jusqu'à %s", cutoff)
    for source, raw_table in [
        ("orders.customers", "pg_customers"),
        (f"(SELECT * FROM orders.orders WHERE created_at <= '{cutoff}') o", "pg_orders"),
        (f"(SELECT * FROM orders.order_items WHERE order_created_at <= '{cutoff}') i", "pg_order_items"),
        (f"(SELECT * FROM payments.payments WHERE created_at <= '{cutoff}') p", "pg_payments"),
        ("inventory.warehouses", "pg_warehouses"),
    ]:
        pg_table = source.split(" FROM ")[1].split(" ")[0] if source.startswith("(") else source
        df = jdbc(spark, source)
        # char(3) et uuid arrivent en types JDBC exotiques : on normalise en texte brut
        for c, t in df.dtypes:
            if t not in ("int", "bigint", "timestamp", "string", "boolean", "double", "date"):
                df = df.withColumn(c, F.col(c).cast("string"))
        write_delta(meta(df, f"postgresql:{pg_table}"), "raw", raw_table, mode="append", partition_by=["_ingest_date"])

    from pymongo import MongoClient  # noqa: PLC0415

    client = MongoClient(os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"), serverSelectionTimeoutMS=3000)
    docs = list(client[os.environ.get("MONGO_DATABASE", "market")]["catalog"].find({}, {"_id": 0}))
    rows = [
        {
            "product_id": int(d["product_id"]), "name": d.get("name"), "category": d.get("category"),
            "price_cents": int(d.get("price_cents", 0)), "currency": d.get("currency"), "status": d.get("status"),
            "region": d.get("region"), "tags": json.dumps(d.get("tags", []), ensure_ascii=False),
            "attributes": json.dumps(d.get("attributes", {}), ensure_ascii=False, default=str),
            "indexed_at": str(d.get("indexed_at")),
        }
        for d in docs
    ]
    schema = "product_id INT, name STRING, category STRING, price_cents BIGINT, currency STRING, status STRING, region STRING, tags STRING, attributes STRING, indexed_at STRING"
    write_delta(meta(spark.createDataFrame(rows, schema), "mongodb:market.catalog"), "raw", "mongo_catalog", mode="append", partition_by=["_ingest_date"])


# =============================================================== 2. STAGING
def latest_batch(df):
    from pyspark.sql import functions as F  # noqa: PLC0415

    last = df.agg(F.max("_batch_id")).collect()[0][0]
    return df.where(F.col("_batch_id") == last)


def stage_staging(spark) -> None:
    from pyspark.sql import functions as F  # noqa: PLC0415

    from schemas import CLICK_EVENT, ORDER_EVENT, STOCK_EVENT  # noqa: PLC0415

    salt = os.environ["PII_SALT"]
    customers = latest_batch(read_delta(spark, "raw", "pg_customers"))
    # RGPD : l'email devient un code (SHA-256 salé, stable pour les jointures) ; le nom n'est pas conservé.
    # Clients inscrits en ligne (rôle customer) : pas d'email dans orders (il reste dans Auth) → le code
    # est calculé sur l'identifiant de compte, salé lui aussi.
    identity = F.coalesce(F.lower(F.trim("email")), F.concat(F.lit("user:"), F.col("user_id").cast("string")))
    customers = customers.select(
        F.col("id").alias("customer_id"),
        F.sha2(F.concat(identity, F.lit(salt)), 256).alias("customer_key"),
        F.regexp_extract(F.lower("email"), r"\.([a-z]{2,3})$", 1).alias("email_tld"),
    ).dropDuplicates(["customer_id"])
    write_delta(customers, "staging", "customers")

    orders = latest_batch(read_delta(spark, "raw", "pg_orders")).select(
        F.col("id").cast("bigint").alias("order_id"), "customer_id", "status", "total_cents",
        F.trim("currency").alias("currency"), "failure_reason", "created_at", "updated_at",
    ).dropDuplicates(["order_id"])
    write_delta(orders, "staging", "orders")

    items = latest_batch(read_delta(spark, "raw", "pg_order_items")).select(
        F.col("id").cast("bigint").alias("item_id"), F.col("order_id").cast("bigint"), "product_id", "quantity", "unit_price_cents",
    ).dropDuplicates(["item_id"])
    write_delta(items, "staging", "order_items")

    products = latest_batch(read_delta(spark, "raw", "mongo_catalog")).select(
        "product_id", F.trim("name").alias("name"), "category", "price_cents", "currency", "status", "region", "tags", "attributes",
    ).dropDuplicates(["product_id"])
    write_delta(products, "staging", "products")

    warehouses = latest_batch(read_delta(spark, "raw", "pg_warehouses")).select(F.col("id").alias("warehouse_id"), "name", "city", "capacity_units")
    write_delta(warehouses, "staging", "warehouses")

    # Flux Kafka : JSON parsé, dédoublonné sur event_id (un événement rejoué n'est compté qu'une fois)
    for raw_table, staging_table, schema in [
        ("order_events", "order_events", ORDER_EVENT),
        ("clickstream_events", "click_events", CLICK_EVENT),
        ("stock_events", "stock_events", STOCK_EVENT),
    ]:
        try:
            raw = read_delta(spark, "raw", raw_table)
        except Exception:  # noqa: BLE001 - le streaming n'a peut-être encore rien écrit
            log.warning("raw/%s absent : le job de streaming n'a pas encore tourné", raw_table)
            continue
        parsed = (
            raw.select(F.from_json("value", schema).alias("e"), "partition", "offset", "kafka_timestamp")
            .select("e.*", F.col("partition").alias("_kafka_partition"), F.col("offset").alias("_kafka_offset"), "kafka_timestamp")
            .where(F.col("event_id").isNotNull())
            .dropDuplicates(["event_id"])
            .withColumn("event_date", F.to_date("event_time"))
        )
        write_delta(parsed, "staging", staging_table, partition_by=["event_date"])


# =============================================================== 3. CURATED
def stage_curated(spark) -> list:
    from pyspark.sql import Window  # noqa: PLC0415
    from pyspark.sql import functions as F  # noqa: PLC0415

    from quality import check  # noqa: PLC0415

    results = []

    def curate(df, name, rules, unique_key=None):
        valid, rejected, result = check(df, name, rules, unique_key)
        write_delta(valid, "curated", name)
        write_delta(rejected.withColumn("_batch_id", F.lit(BATCH_ID)), "quarantine", name, mode="append")
        results.append(result)
        log.info("qualité %-14s total=%s valides=%s rejetées=%s (%s %%)", name, result.total, result.valid, result.rejected, result.pass_rate)

    orders = read_delta(spark, "staging", "orders")
    curate(orders, "orders", {
        "order_id_not_null": "order_id IS NOT NULL",
        "customer_not_null": "customer_id IS NOT NULL",
        "total_positive": "total_cents >= 0",
        "status_known": "status IN ('pending','paid','payment_failed','preparing','shipped','delivered','cancelled')",
        "currency_known": "currency IN ('TND','EUR')",
        "created_at_not_future": "created_at <= current_timestamp() + INTERVAL 5 MINUTES",
    }, ["order_id"])

    valid_orders = read_delta(spark, "curated", "orders").select("order_id")
    items = read_delta(spark, "staging", "order_items").join(valid_orders.withColumn("_order_exists", F.lit(True)), "order_id", "left")
    curate(items, "order_items", {
        "quantity_positive": "quantity > 0",
        "price_positive": "unit_price_cents >= 0",
        "order_exists": "_order_exists",
    }, ["item_id"])

    curate(read_delta(spark, "staging", "products"), "products", {
        "name_not_empty": "name IS NOT NULL AND length(name) > 0",
        "price_positive": "price_cents > 0",
        "category_not_null": "category IS NOT NULL",
    }, ["product_id"])

    curate(read_delta(spark, "staging", "customers"), "customers", {"customer_key_not_null": "customer_key IS NOT NULL"}, ["customer_id"])

    try:
        events = read_delta(spark, "staging", "stock_events")
        w = Window.partitionBy("product_id", "warehouse_id").orderBy(F.col("event_time").desc(), F.col("_kafka_offset").desc())
        latest = events.withColumn("_rn", F.row_number().over(w)).where("_rn = 1").drop("_rn")
        curate(latest, "stock_state", {
            "quantity_positive": "quantity >= 0",
            "reserved_coherent": "reserved >= 0 AND reserved <= quantity",
            "capacity_positive": "capacity_units > 0",
        }, ["product_id", "warehouse_id"])
    except Exception:  # noqa: BLE001
        log.warning("staging/stock_events absent : curated/stock_state non construit")

    report = {
        "batch_id": BATCH_ID,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "datasets": [{**r.__dict__, "pass_rate": r.pass_rate} for r in results],
    }
    _put_json(spark, f"reports/quality/{BATCH_ID}.json", report)
    _put_json(spark, "reports/quality/latest.json", report)
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "quality-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return results


# =============================================================== 4. CONSUMPTION
def stage_consumption(spark) -> None:
    from pyspark.sql import functions as F  # noqa: PLC0415

    orders = read_delta(spark, "curated", "orders").where(F.col("status").isin("paid", "preparing", "shipped", "delivered"))
    items = read_delta(spark, "curated", "order_items")
    products = read_delta(spark, "curated", "products").select("product_id", "category", "region")
    sales = items.join(orders.select("order_id", "created_at", "currency"), "order_id").join(products, "product_id", "left")
    sales = sales.withColumn("line_cents", F.col("quantity") * F.col("unit_price_cents")).withColumn(
        "sale_date", F.to_date(F.from_utc_timestamp("created_at", os.environ.get("BUSINESS_TIMEZONE", "Europe/Paris")))
    )

    write_delta(
        sales.groupBy("sale_date", "category", "currency").agg(
            F.countDistinct("order_id").alias("orders"), F.sum("quantity").alias("units"), F.sum("line_cents").alias("revenue_cents")
        ),
        "consumption", "daily_sales_by_category",
    )
    write_delta(
        sales.groupBy("region", "currency").agg(
            F.countDistinct("order_id").alias("orders"), F.sum("quantity").alias("units"), F.sum("line_cents").alias("revenue_cents")
        ),
        "consumption", "sales_by_region",
    )

    try:
        stock = read_delta(spark, "curated", "stock_state")
        fill = stock.groupBy("warehouse_id", "warehouse_name").agg(
            F.max("capacity_units").alias("capacity_units"), F.sum("quantity").alias("used_units"),
            F.sum("reserved").alias("reserved_units"), F.max("event_time").alias("last_event"),
        )
        fill = fill.withColumn("fill_rate", F.round(100 * F.col("used_units") / F.col("capacity_units"), 1)).withColumn(
            "status", F.when(F.col("fill_rate") > 90, "near_saturation").otherwise("normal")
        )
        write_delta(fill, "consumption", "warehouse_fill")
    except Exception:  # noqa: BLE001
        log.warning("curated/stock_state absent : consumption/warehouse_fill non construit")

    try:
        clicks = read_delta(spark, "staging", "click_events")
        per_session = clicks.groupBy("event_date", "session_id").agg(
            F.max(F.when(F.col("event_type") == "add_to_cart", 1).otherwise(0)).alias("carted"),
            F.max(F.when(F.col("event_type") == "checkout_started", 1).otherwise(0)).alias("checkout"),
            F.max(F.when(F.col("event_type") == "purchase", 1).otherwise(0)).alias("purchased"),
        )
        funnel = per_session.groupBy("event_date").agg(
            F.count("*").alias("sessions"), F.sum("carted").alias("sessions_with_cart"),
            F.sum("checkout").alias("checkouts"), F.sum("purchased").alias("purchases"),
        ).withColumn("cart_abandon_rate", F.round(100 * (1 - F.col("checkouts") / F.col("sessions_with_cart")), 1))
        write_delta(funnel, "consumption", "funnel_daily")
    except Exception:  # noqa: BLE001
        log.warning("staging/click_events absent : consumption/funnel_daily non construit")


# =============================================================== 5. CATALOGUE
def _put_json(spark, key: str, payload: dict) -> None:
    import boto3  # noqa: PLC0415

    s3 = boto3.client(
        "s3", endpoint_url=os.environ["S3_ENDPOINT"], aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"], region_name="us-east-1",
    )
    s3.put_object(Bucket="lakehouse", Key=key, Body=json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode())


def stage_catalog(spark) -> None:
    import yaml  # noqa: PLC0415
    from delta.tables import DeltaTable  # noqa: PLC0415

    declared = yaml.safe_load((Path(__file__).parent / "catalog.yaml").read_text(encoding="utf-8"))
    entries = []
    for name, meta in declared["datasets"].items():
        zone, table = name.split("/")
        location = path(zone, table)
        entry = {"dataset": name, **meta, "location": location}
        try:
            dt = DeltaTable.forPath(spark, location)
            last = dt.history(1).collect()[0]
            df = dt.toDF()
            entry.update({
                "format": "delta",
                "version": last["version"],
                "last_updated": last["timestamp"].isoformat(),
                "last_operation": last["operation"],
                "rows": df.count(),
                "columns": [f"{f.name}:{f.dataType.simpleString()}" for f in df.schema.fields],
            })
        except Exception:  # noqa: BLE001
            entry["status"] = "absent"
        entries.append(entry)
    catalog = {"generated_at": datetime.now(timezone.utc).isoformat(), "batch_id": BATCH_ID, "owners": declared["owners"], "datasets": entries}
    _put_json(spark, "_catalog/catalog.json", catalog)

    lines = ["# Catalogue de données — Made in Tunisia", "", f"Généré le {catalog['generated_at']} (batch `{BATCH_ID}`) par `data/lakehouse/pipeline.py`.", "",
             "| Jeu de données | Zone | Source | Responsable | Lignes | Version Delta | Mis à jour |", "|---|---|---|---|---|---|---|"]
    for e in entries:
        lines.append(f"| `{e['dataset']}` | {e['zone']} | {e.get('source', '')} | {e.get('owner', '')} | {e.get('rows', '—')} | {e.get('version', '—')} | {e.get('last_updated', 'absent')[:19]} |")
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "data-catalog.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.info("catalogue : %s jeux de données → s3a://lakehouse/_catalog/catalog.json et docs/data-catalog.md", len(entries))


STAGES = {"raw": stage_raw, "staging": stage_staging, "curated": stage_curated, "consumption": stage_consumption, "catalog": stage_catalog}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=list(STAGES), help="n'exécuter qu'une étape")
    args = parser.parse_args()
    spark = spark_session("mit-lakehouse", shuffle_partitions=4, memory="2g")
    log.info("batch %s", BATCH_ID)
    try:
        for name, stage in STAGES.items():
            if args.only and name != args.only:
                continue
            log.info("===== %s", name)
            stage(spark)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()

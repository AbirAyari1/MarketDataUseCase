"""Schémas Spark des événements Kafka (miroir de contracts/events/*.json)."""
from pyspark.sql.types import IntegerType, LongType, StringType, StructField, StructType, TimestampType

ORDER_EVENT = StructType(
    [
        StructField("event_id", StringType()),
        StructField("event_type", StringType()),
        StructField("event_time", TimestampType()),
        StructField("schema_version", IntegerType()),
        StructField("order_id", LongType()),
        StructField("customer_id", IntegerType()),
        StructField("status", StringType()),
        StructField("total_cents", LongType()),
        StructField("currency", StringType()),
        StructField("items_count", IntegerType()),
        StructField("failure_reason", StringType()),
    ]
)

CLICK_EVENT = StructType(
    [
        StructField("event_id", StringType()),
        StructField("event_type", StringType()),
        StructField("event_time", TimestampType()),
        StructField("schema_version", IntegerType()),
        StructField("session_id", StringType()),
        StructField("customer_id", IntegerType()),
        StructField("product_id", IntegerType()),
        StructField("category", StringType()),
        StructField("price_cents", LongType()),
        StructField("quantity", IntegerType()),
        StructField("search_query", StringType()),
        StructField("device", StringType()),
        StructField("country", StringType()),
    ]
)

STOCK_EVENT = StructType(
    [
        StructField("event_id", StringType()),
        StructField("event_type", StringType()),
        StructField("event_time", TimestampType()),
        StructField("schema_version", IntegerType()),
        StructField("product_id", IntegerType()),
        StructField("warehouse_id", IntegerType()),
        StructField("warehouse_name", StringType()),
        StructField("capacity_units", IntegerType()),
        StructField("quantity", IntegerType()),
        StructField("reserved", IntegerType()),
        StructField("low_threshold", IntegerType()),
        StructField("delta", IntegerType()),
        StructField("order_id", LongType()),
    ]
)

TOPICS = {"order-events": ORDER_EVENT, "clickstream-events": CLICK_EVENT, "stock-events": STOCK_EVENT}

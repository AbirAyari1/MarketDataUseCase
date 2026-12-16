# Catalogue de données — Made in Tunisia

Généré le 2026-12-16T20:39:10.117209+00:00 (batch `20261216T203639-4efff5`) par `data/lakehouse/pipeline.py`.

| Jeu de données | Zone | Source | Responsable | Lignes | Version Delta | Mis à jour |
|---|---|---|---|---|---|---|
| `raw/pg_customers` | raw | PostgreSQL orders.customers (JDBC, lake_reader) | data-platform | 1759 | 5 | 2026-12-16T21:36:52 |
| `raw/pg_orders` | raw | PostgreSQL orders.orders | data-platform | 1012065 | 5 | 2026-12-16T21:37:03 |
| `raw/pg_order_items` | raw | PostgreSQL orders.order_items | data-platform | 2013403 | 5 | 2026-12-16T21:37:09 |
| `raw/pg_payments` | raw | PostgreSQL payments.payments | data-platform | 10578 | 5 | 2026-12-16T21:37:12 |
| `raw/pg_warehouses` | raw | PostgreSQL inventory.warehouses | data-platform | 18 | 5 | 2026-12-16T21:37:16 |
| `raw/mongo_catalog` | raw | MongoDB market.catalog | data-platform | 294 | 5 | 2026-12-16T21:37:23 |
| `raw/order_events` | raw | Kafka order-events | data-platform | 15271 | 156 | 2026-12-16T18:24:04 |
| `raw/clickstream_events` | raw | Kafka clickstream-events | data-platform | 103326 | 140 | 2026-12-16T18:44:09 |
| `raw/stock_events` | raw | Kafka stock-events | data-platform | 22262 | 155 | 2026-12-16T18:38:37 |
| `staging/customers` | staging | raw/pg_customers | data-platform | 452 | 5 | 2026-12-16T21:37:30 |
| `staging/orders` | staging | raw/pg_orders | data-platform | 203970 | 5 | 2026-12-16T21:37:36 |
| `staging/order_items` | staging | raw/pg_order_items | data-platform | 405034 | 5 | 2026-12-16T21:37:42 |
| `staging/products` | staging | raw/mongo_catalog | catalog | 63 | 5 | 2026-12-16T21:37:46 |
| `staging/order_events` | staging | raw/order_events | data-platform | 7945 | 5 | 2026-12-16T21:37:57 |
| `staging/click_events` | staging | raw/clickstream_events | data-platform | 53102 | 5 | 2026-12-16T21:38:04 |
| `staging/stock_events` | staging | raw/stock_events | logistics | 11564 | 5 | 2026-12-16T21:38:09 |
| `curated/orders` | curated | staging/orders | sales | 203970 | 7 | 2026-12-16T21:38:15 |
| `curated/order_items` | curated | staging/order_items | sales | 405034 | 5 | 2026-12-16T21:38:21 |
| `curated/products` | curated | staging/products | catalog | 63 | 5 | 2026-12-16T21:38:26 |
| `curated/customers` | curated | staging/customers | sales | 452 | 5 | 2026-12-16T21:38:30 |
| `curated/stock_state` | curated | staging/stock_events | logistics | 117 | 5 | 2026-12-16T21:38:34 |
| `consumption/daily_sales_by_category` | consumption | curated/orders + order_items + products | sales | 1296 | 5 | 2026-12-16T21:38:39 |
| `consumption/sales_by_region` | consumption | curated/order_items + products | sales | 25 | 5 | 2026-12-16T21:38:44 |
| `consumption/warehouse_fill` | consumption | curated/stock_state | logistics | 3 | 11 | 2026-12-16T21:38:48 |
| `consumption/funnel_daily` | consumption | staging/click_events | sales | 5 | 5 | 2026-12-16T21:38:54 |

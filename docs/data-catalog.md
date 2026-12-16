# Catalogue de données — Made in Tunisia

Généré le 2026-12-16T17:35:44.113199+00:00 (batch `20261216T173227-62edca`) par `data/lakehouse/pipeline.py`.

| Jeu de données | Zone | Source | Responsable | Lignes | Version Delta | Mis à jour |
|---|---|---|---|---|---|---|
| `raw/pg_customers` | raw | PostgreSQL orders.customers (JDBC, lake_reader) | data-platform | 1307 | 4 | 2026-12-16T18:32:42 |
| `raw/pg_orders` | raw | PostgreSQL orders.orders | data-platform | 808095 | 4 | 2026-12-16T18:32:52 |
| `raw/pg_order_items` | raw | PostgreSQL orders.order_items | data-platform | 1608369 | 4 | 2026-12-16T18:33:06 |
| `raw/pg_payments` | raw | PostgreSQL payments.payments | data-platform | 7137 | 4 | 2026-12-16T18:33:10 |
| `raw/pg_warehouses` | raw | PostgreSQL inventory.warehouses | data-platform | 15 | 4 | 2026-12-16T18:33:11 |
| `raw/mongo_catalog` | raw | MongoDB market.catalog | data-platform | 231 | 4 | 2026-12-16T18:33:20 |
| `raw/order_events` | raw | Kafka order-events | data-platform | 15271 | 156 | 2026-12-16T18:24:04 |
| `raw/clickstream_events` | raw | Kafka clickstream-events | data-platform | 103324 | 138 | 2026-12-16T18:22:12 |
| `raw/stock_events` | raw | Kafka stock-events | data-platform | 22258 | 154 | 2026-12-16T16:12:05 |
| `staging/customers` | staging | raw/pg_customers | data-platform | 450 | 4 | 2026-12-16T18:33:30 |
| `staging/orders` | staging | raw/pg_orders | data-platform | 203955 | 4 | 2026-12-16T18:33:46 |
| `staging/order_items` | staging | raw/pg_order_items | data-platform | 405018 | 4 | 2026-12-16T18:33:53 |
| `staging/products` | staging | raw/mongo_catalog | catalog | 63 | 4 | 2026-12-16T18:33:58 |
| `staging/order_events` | staging | raw/order_events | data-platform | 7945 | 4 | 2026-12-16T18:34:09 |
| `staging/click_events` | staging | raw/clickstream_events | data-platform | 53100 | 4 | 2026-12-16T18:34:18 |
| `staging/stock_events` | staging | raw/stock_events | logistics | 11560 | 4 | 2026-12-16T18:34:26 |
| `curated/orders` | curated | staging/orders | sales | 203955 | 6 | 2026-12-16T18:34:33 |
| `curated/order_items` | curated | staging/order_items | sales | 405018 | 4 | 2026-12-16T18:34:41 |
| `curated/products` | curated | staging/products | catalog | 63 | 4 | 2026-12-16T18:34:46 |
| `curated/customers` | curated | staging/customers | sales | 450 | 4 | 2026-12-16T18:34:51 |
| `curated/stock_state` | curated | staging/stock_events | logistics | 117 | 4 | 2026-12-16T18:34:57 |
| `consumption/daily_sales_by_category` | consumption | curated/orders + order_items + products | sales | 1296 | 4 | 2026-12-16T18:35:06 |
| `consumption/sales_by_region` | consumption | curated/order_items + products | sales | 25 | 4 | 2026-12-16T18:35:11 |
| `consumption/warehouse_fill` | consumption | curated/stock_state | logistics | 3 | 4 | 2026-12-16T18:35:16 |
| `consumption/funnel_daily` | consumption | staging/click_events | sales | 5 | 4 | 2026-12-16T18:35:22 |

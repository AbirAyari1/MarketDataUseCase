# Catalogue de données — Qallaline

Généré le 2026-12-17T17:41:08.007189+00:00 (batch `20261217T172416-43588e`) par `data/lakehouse/pipeline.py`.

| Jeu de données | Zone | Source | Responsable | Lignes | Version Delta | Mis à jour |
|---|---|---|---|---|---|---|
| `raw/pg_customers` | raw | PostgreSQL orders.customers (JDBC, lake_reader) | data-platform | 2219 | 6 | 2026-12-17T18:25:23 |
| `raw/pg_orders` | raw | PostgreSQL orders.orders | data-platform | 1216128 | 6 | 2026-12-17T18:25:55 |
| `raw/pg_order_items` | raw | PostgreSQL orders.order_items | data-platform | 2418534 | 6 | 2026-12-17T18:26:14 |
| `raw/pg_payments` | raw | PostgreSQL payments.payments | data-platform | 14086 | 6 | 2026-12-17T18:26:29 |
| `raw/pg_warehouses` | raw | PostgreSQL inventory.warehouses | data-platform | 21 | 6 | 2026-12-17T18:26:44 |
| `raw/mongo_catalog` | raw | MongoDB market.catalog | data-platform | 357 | 6 | 2026-12-17T18:27:23 |
| `raw/order_events` | raw | Kafka order-events | data-platform | 15493 | 187 | 2026-12-17T16:39:41 |
| `raw/clickstream_events` | raw | Kafka clickstream-events | data-platform | 103441 | 185 | 2026-12-17T17:50:10 |
| `raw/stock_events` | raw | Kafka stock-events | data-platform | 23220 | 190 | 2026-12-17T16:30:15 |
| `staging/customers` | staging | raw/pg_customers | data-platform | 460 | 6 | 2026-12-17T18:28:17 |
| `staging/orders` | staging | raw/pg_orders | data-platform | 204063 | 6 | 2026-12-17T18:28:51 |
| `staging/order_items` | staging | raw/pg_order_items | data-platform | 405131 | 6 | 2026-12-17T18:29:41 |
| `staging/products` | staging | raw/mongo_catalog | catalog | 63 | 6 | 2026-12-17T18:30:22 |
| `staging/order_events` | staging | raw/order_events | data-platform | 8167 | 6 | 2026-12-17T18:31:34 |
| `staging/click_events` | staging | raw/clickstream_events | data-platform | 53217 | 6 | 2026-12-17T18:32:18 |
| `staging/stock_events` | staging | raw/stock_events | logistics | 12522 | 6 | 2026-12-17T18:32:55 |
| `curated/orders` | curated | staging/orders | sales | 204063 | 8 | 2026-12-17T18:33:31 |
| `curated/order_items` | curated | staging/order_items | sales | 405131 | 6 | 2026-12-17T18:34:12 |
| `curated/products` | curated | staging/products | catalog | 63 | 6 | 2026-12-17T18:34:43 |
| `curated/customers` | curated | staging/customers | sales | 460 | 6 | 2026-12-17T18:35:23 |
| `curated/stock_state` | curated | staging/stock_events | logistics | 122 | 6 | 2026-12-17T18:35:52 |
| `consumption/daily_sales_by_category` | consumption | curated/orders + order_items + products | sales | 1300 | 6 | 2026-12-17T18:36:36 |
| `consumption/sales_by_region` | consumption | curated/order_items + products | sales | 25 | 6 | 2026-12-17T18:37:05 |
| `consumption/warehouse_fill` | consumption | curated/stock_state | logistics | 3 | 14 | 2026-12-17T18:37:35 |
| `consumption/funnel_daily` | consumption | staging/click_events | sales | 6 | 6 | 2026-12-17T18:38:04 |

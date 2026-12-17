# Test de sauvegarde et restauration — 17/12/2026 19:14

Sauvegarde PostgreSQL : `market-20261217-191408.dump` (12.9 Mo, 3.2 s)
Sauvegarde MongoDB : `catalog-20261217-191408.json` (63 documents)

Restauration dans `market_restore_test` : 15.4 s

| Table | Lignes source | Lignes restaurées | Contrôle | Résultat |
|---|---|---|---|---|
| `orders.customers` | 460 | 460 | — | OK |
| `orders.orders` | 204067 | 204067 | somme identique | OK |
| `orders.order_items` | 405135 | 405135 | somme identique | OK |
| `orders.idempotency_keys` | 4067 | 4067 | — | OK |
| `orders.outbox` | 729 | 729 | — | OK |
| `orders.saga_compensations` | 13 | 13 | — | OK |
| `inventory.warehouses` | 3 | 3 | — | OK |
| `inventory.stock` | 108 | 108 | somme identique | OK |
| `inventory.reservations` | 5182 | 5182 | — | OK |
| `inventory.outbox` | 1622 | 1622 | — | OK |
| `payments.payments` | 3510 | 3510 | — | OK |
| `payments.test_cards` | 3 | 3 | — | OK |
| `auth.users` | 144 | 144 | — | OK |
| `auth.roles` | 6 | 6 | — | OK |
| `auth.user_roles` | 144 | 144 | — | OK |
| `analytics.order_metrics` | 159 | 159 | — | OK |
| `analytics.click_metrics` | 162 | 162 | — | OK |
| `analytics.alerts` | 3583 | 3583 | — | OK |
| `analytics.stock_state` | 122 | 122 | — | OK |
| `batch.job_runs` | 49 | 49 | — | OK |
| `mongodb catalog` | 63 | 63 | product_id identiques | OK |

**Résultat : restauration complète et identique.** Bases de test supprimées.

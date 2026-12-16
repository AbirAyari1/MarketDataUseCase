# Test de sauvegarde et restauration — 15/11/2026 19:06

Sauvegarde PostgreSQL : `market-20261115-190602.dump` (12.0 Mo, 1.7 s)
Sauvegarde MongoDB : `catalog-20261115-190602.json` (62 documents)

Restauration dans `market_restore_test` : 2.1 s

| Table | Lignes source | Lignes restaurées | Contrôle | Résultat |
|---|---|---|---|---|
| `orders.customers` | 400 | 400 | — | OK |
| `orders.orders` | 200207 | 200207 | somme identique | OK |
| `orders.order_items` | 399333 | 399333 | somme identique | OK |
| `orders.idempotency_keys` | 207 | 207 | — | OK |
| `inventory.warehouses` | 3 | 3 | — | OK |
| `inventory.stock` | 106 | 106 | somme identique | OK |
| `inventory.reservations` | 286 | 286 | — | OK |
| `payments.payments` | 190 | 190 | — | OK |
| `auth.users` | 9 | 9 | — | OK |
| `auth.roles` | 5 | 5 | — | OK |
| `auth.user_roles` | 9 | 9 | — | OK |
| `analytics.order_metrics` | 10 | 10 | — | OK |
| `analytics.alerts` | 214 | 214 | — | OK |
| `analytics.stock_state` | 106 | 106 | — | OK |
| `mongodb catalog` | 62 | 62 | product_id identiques | OK |

**Résultat : restauration complète et identique.** Bases de test supprimées.

-- Démonstration index et partitionnement (volet 1) — rien n'est modifié : tout se passe dans une
-- transaction annulée à la fin.
-- Lancer : scripts\demo-explain.ps1  (résultat écrit dans docs\explain-results.txt)
\pset pager off
\timing off
BEGIN;
-- Paramètres tirés des données (aucune valeur figée) : produit le plus vendu, dernier mois complet
SELECT product_id AS demo_product FROM orders.order_items GROUP BY product_id ORDER BY count(*) DESC LIMIT 1 \gset
SELECT date_trunc('month', now()) - interval '1 month' AS month_start, date_trunc('month', now()) AS month_end \gset
\echo 'Produit étudié : ' :demo_product ' — mois étudié : ' :'month_start'

\echo ''
\echo '================================================================================'
\echo ' Requête 1 — commandes en échec de paiement (alertes, suivi fraude) : ~0,05 % des lignes'
\echo '================================================================================'
\echo ''
\echo '--- 1a. SANS index (status, created_at) : toutes les partitions sont parcourues'
DROP INDEX orders.idx_orders_status_created;
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT id, customer_id, total_cents, created_at FROM orders.orders
WHERE status = 'payment_failed' ORDER BY created_at DESC LIMIT 50;

\echo ''
\echo '--- 1b. AVEC index (status, created_at DESC) : accès direct aux lignes concernées, déjà triées'
CREATE INDEX idx_orders_status_created ON orders.orders (status, created_at DESC);
ANALYZE orders.orders;
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT id, customer_id, total_cents, created_at FROM orders.orders
WHERE status = 'payment_failed' ORDER BY created_at DESC LIMIT 50;

\echo '================================================================================'
\echo ' Requête 2 — combien de pièces vendues pour un produit (alerte rupture, catalogue)'
\echo '================================================================================'
\echo ''
\echo '--- 2a. SANS index sur order_items.product_id'
DROP INDEX orders.idx_order_items_product;
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT sum(quantity) FROM orders.order_items WHERE product_id = :demo_product;

\echo ''
\echo '--- 2b. AVEC index (product_id) INCLUDE (quantity) : lecture de l index seul'
CREATE INDEX idx_order_items_product_qty ON orders.order_items (product_id) INCLUDE (quantity);
ANALYZE orders.order_items;
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT sum(quantity) FROM orders.order_items WHERE product_id = :demo_product;

\echo ''
\echo '================================================================================'
\echo ' Requête 3 — chiffre d affaires du mois dernier : élagage des partitions mensuelles'
\echo '================================================================================'
\echo ''
\echo '--- 3a. Filtre sur created_at : seule la partition du mois est lue'
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT count(*), sum(total_cents) FROM orders.orders
WHERE created_at >= :'month_start' AND created_at < :'month_end' AND status = 'delivered';

\echo ''
\echo '--- 3b. Même calcul sans filtre de date exploitable : toutes les partitions sont lues'
EXPLAIN (ANALYZE, BUFFERS, SUMMARY ON)
SELECT count(*), sum(total_cents) FROM orders.orders
WHERE to_char(created_at, 'YYYY-MM') = to_char(:'month_start'::timestamptz, 'YYYY-MM') AND status = 'delivered';

ROLLBACK;
\echo ''
\echo 'Transaction annulée : les index d origine sont restaurés, rien n a changé.'

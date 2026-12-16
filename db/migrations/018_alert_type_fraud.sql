-- 018 — Type d'alerte « fraud_suspected » (ADR-012) : test de cartes (3 refus en 5 min pour un même client)
-- et carte signalée volée. La contrainte de 003 ne le connaissait pas : Spark échouait à l'insertion.
ALTER TABLE analytics.alerts DROP CONSTRAINT IF EXISTS alerts_alert_type_check;
ALTER TABLE analytics.alerts ADD CONSTRAINT alerts_alert_type_check CHECK (alert_type IN (
    'low_stock', 'payment_failure', 'payment_failure_spike', 'order_spike',
    'abandoned_cart', 'warehouse_saturation', 'fraud_suspected'));

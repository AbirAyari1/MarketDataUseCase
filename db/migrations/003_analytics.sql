-- 003 — Schéma analytics : résultats du traitement temps réel (Spark Structured Streaming).
-- Écrit par streaming_svc, lu par dashboard_svc (lecture seule). Les clés primaires rendent
-- chaque écriture idempotente : rejouer un micro-batch après une panne réécrit les mêmes lignes
-- (UPSERT) ou est ignoré (ON CONFLICT DO NOTHING) → effet exactly-once côté sink.

CREATE SCHEMA IF NOT EXISTS analytics;

-- Commandes agrégées par fenêtre d'une minute (fenêtre fixe, watermark 2 min)
CREATE TABLE analytics.order_metrics (
    window_start     timestamptz PRIMARY KEY,
    window_end       timestamptz NOT NULL,
    orders_created   integer NOT NULL DEFAULT 0,
    orders_paid      integer NOT NULL DEFAULT 0,
    orders_failed    integer NOT NULL DEFAULT 0,
    revenue_cents    bigint  NOT NULL DEFAULT 0,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- Trafic par fenêtre d'une minute
CREATE TABLE analytics.click_metrics (
    window_start     timestamptz PRIMARY KEY,
    window_end       timestamptz NOT NULL,
    events           integer NOT NULL DEFAULT 0,
    sessions         integer NOT NULL DEFAULT 0,
    add_to_cart      integer NOT NULL DEFAULT 0,
    checkouts        integer NOT NULL DEFAULT 0,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- Dernier état connu de chaque ligne de stock (alimenté par le topic stock-events)
CREATE TABLE analytics.stock_state (
    product_id      integer NOT NULL,
    warehouse_id    integer NOT NULL,
    warehouse_name  text    NOT NULL,
    capacity_units  integer NOT NULL,
    quantity        integer NOT NULL,
    reserved        integer NOT NULL,
    low_threshold   integer NOT NULL,
    event_time      timestamptz NOT NULL,
    PRIMARY KEY (product_id, warehouse_id)
);

-- Alertes temps réel. alert_id est déterministe (type + clé + fenêtre) → pas de doublon au rejeu.
CREATE TABLE analytics.alerts (
    alert_id     text PRIMARY KEY,
    alert_type   text NOT NULL CHECK (alert_type IN ('low_stock','payment_failure','payment_failure_spike','order_spike','abandoned_cart','warehouse_saturation')),
    severity     text NOT NULL CHECK (severity IN ('info','warning','critical')),
    title        text NOT NULL,
    details      jsonb NOT NULL DEFAULT '{}'::jsonb,
    event_time   timestamptz NOT NULL,
    detected_at  timestamptz NOT NULL DEFAULT now(),
    acknowledged boolean NOT NULL DEFAULT false
);
CREATE INDEX idx_alerts_event_time ON analytics.alerts (event_time DESC);
CREATE INDEX idx_alerts_type_time  ON analytics.alerts (alert_type, event_time DESC);

-- Rôles : le job Spark écrit, l'API du tableau de bord lit
REVOKE ALL ON SCHEMA analytics FROM PUBLIC;
GRANT USAGE ON SCHEMA analytics TO streaming_svc, dashboard_svc;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA analytics TO streaming_svc;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO dashboard_svc;
GRANT UPDATE (acknowledged) ON analytics.alerts TO dashboard_svc;
ALTER ROLE streaming_svc SET search_path = analytics;
ALTER ROLE dashboard_svc SET search_path = analytics;

-- 012 — Outbox transactionnel (ADR-006, ADR-010) pour les services Commandes et Stock.
-- L'événement Kafka est écrit dans la MÊME transaction que la donnée métier : la commande et son
-- événement sont enregistrés ensemble, ou pas du tout. Un relais (market_common.outbox), dans chaque
-- service, publie ensuite les lignes dans l'ordre et les marque publiées après l'accusé de Kafka (acks=all).
-- Garantie : au moins une fois. Les consommateurs dédoublonnent par event_id (Spark) ou par commande (Neo4j).
CREATE TABLE IF NOT EXISTS orders.outbox (
    id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic        text        NOT NULL,
    msg_key      text        NOT NULL,
    event_type   text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    attempts     integer     NOT NULL DEFAULT 0,
    last_error   text
);
-- Le relais ne lit que les lignes en attente : index partiel, minuscule en régime normal.
CREATE INDEX IF NOT EXISTS idx_orders_outbox_pending ON orders.outbox (id) WHERE published_at IS NULL;
-- Purge des lignes publiées anciennes
CREATE INDEX IF NOT EXISTS idx_orders_outbox_published ON orders.outbox (published_at) WHERE published_at IS NOT NULL;
GRANT SELECT, INSERT, UPDATE, DELETE ON orders.outbox TO orders_svc;

CREATE TABLE IF NOT EXISTS inventory.outbox (
    id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic        text        NOT NULL,
    msg_key      text        NOT NULL,
    event_type   text        NOT NULL,
    payload      jsonb       NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    attempts     integer     NOT NULL DEFAULT 0,
    last_error   text
);
CREATE INDEX IF NOT EXISTS idx_inventory_outbox_pending ON inventory.outbox (id) WHERE published_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_inventory_outbox_published ON inventory.outbox (published_at) WHERE published_at IS NOT NULL;
GRANT SELECT, INSERT, UPDATE, DELETE ON inventory.outbox TO inventory_svc;

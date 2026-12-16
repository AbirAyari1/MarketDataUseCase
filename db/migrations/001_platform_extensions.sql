-- 001 — Compléments au modèle de référence du PDF (volet 1)
-- Les tables étaient vides : on peut recréer orders en table partitionnée sans migration de données.
-- Exécuté par db/migrate.py dans une seule transaction (tout ou rien).

------------------------------------------------------------------
-- orders : partitionnement mensuel + idempotence + devise
------------------------------------------------------------------
DROP TABLE IF EXISTS orders.order_items;
DROP TABLE IF EXISTS orders.orders;

CREATE TABLE orders.orders (
    id               bigint GENERATED ALWAYS AS IDENTITY,
    customer_id      integer     NOT NULL REFERENCES orders.customers(id),
    status           text        NOT NULL DEFAULT 'pending',
    total_cents      integer     NOT NULL DEFAULT 0,
    currency         char(3)     NOT NULL DEFAULT 'TND',
    idempotency_key  uuid        NOT NULL,
    failure_reason   text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    -- la clé de partition doit faire partie de la clé primaire
    CONSTRAINT pk_orders PRIMARY KEY (id, created_at),
    CONSTRAINT chk_orders_total    CHECK (total_cents >= 0),
    CONSTRAINT chk_orders_currency CHECK (currency IN ('TND', 'EUR')),
    CONSTRAINT chk_orders_status   CHECK (status IN ('pending','paid','payment_failed','preparing','shipped','delivered','cancelled'))
) PARTITION BY RANGE (created_at);

-- Idempotence : une clé ne peut créer qu'une commande. Table séparée car un index
-- unique sur une table partitionnée doit contenir la clé de partition.
CREATE TABLE orders.idempotency_keys (
    idempotency_key uuid PRIMARY KEY,
    order_id        bigint      NOT NULL,
    order_created_at timestamptz NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE orders.order_items (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id         bigint      NOT NULL,
    order_created_at timestamptz NOT NULL,
    product_id       integer     NOT NULL,          -- lien applicatif vers le catalogue (pas de FK)
    quantity         integer     NOT NULL,
    unit_price_cents integer     NOT NULL,
    CONSTRAINT fk_order_items_order FOREIGN KEY (order_id, order_created_at)
        REFERENCES orders.orders(id, created_at) ON DELETE CASCADE,
    CONSTRAINT chk_order_items_quantity CHECK (quantity > 0),
    CONSTRAINT chk_order_items_price    CHECK (unit_price_cents >= 0)
);

-- Partitions : un mois par partition, de novembre 2026 à juin 2027, plus une partition par défaut.
DO $$
DECLARE m date := date '2026-11-01';
BEGIN
    WHILE m < date '2027-07-01' LOOP
        EXECUTE format(
            'CREATE TABLE orders.orders_%s PARTITION OF orders.orders FOR VALUES FROM (%L) TO (%L)',
            to_char(m, 'YYYY_MM'), m, (m + interval '1 month')::date);
        m := (m + interval '1 month')::date;
    END LOOP;
END $$;
CREATE TABLE orders.orders_default PARTITION OF orders.orders DEFAULT;

CREATE INDEX idx_orders_created_at      ON orders.orders (created_at DESC);
CREATE INDEX idx_orders_status_created  ON orders.orders (status, created_at DESC);
CREATE INDEX idx_orders_customer_id     ON orders.orders (customer_id);
CREATE INDEX idx_order_items_order      ON orders.order_items (order_id, order_created_at);
CREATE INDEX idx_order_items_product    ON orders.order_items (product_id);

------------------------------------------------------------------
-- inventory : stock réservé, seuil d'alerte, réservations idempotentes
------------------------------------------------------------------
ALTER TABLE inventory.stock
    ADD COLUMN reserved      integer NOT NULL DEFAULT 0,
    ADD COLUMN low_threshold integer NOT NULL DEFAULT 3,
    ADD COLUMN updated_at    timestamptz NOT NULL DEFAULT now(),
    ADD CONSTRAINT chk_stock_reserved CHECK (reserved >= 0 AND reserved <= quantity);

ALTER TABLE inventory.warehouses
    ADD COLUMN city text,
    ADD CONSTRAINT uq_warehouses_name UNIQUE (name);

CREATE TABLE inventory.reservations (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id     bigint      NOT NULL,             -- lien applicatif vers orders (pas de FK entre services)
    product_id   integer     NOT NULL,
    warehouse_id integer     NOT NULL REFERENCES inventory.warehouses(id),
    quantity     integer     NOT NULL CHECK (quantity > 0),
    status       text        NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved','released','committed')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_reservation_line UNIQUE (order_id, product_id, warehouse_id)
);
CREATE INDEX idx_reservations_order ON inventory.reservations (order_id);
-- Index partiel : la liste des produits bientôt en rupture ne lit que les lignes concernées
CREATE INDEX idx_stock_low ON inventory.stock (product_id) WHERE quantity - reserved <= low_threshold;

------------------------------------------------------------------
-- payments : devise, idempotence, motif d'échec
------------------------------------------------------------------
ALTER TABLE payments.payments
    ALTER COLUMN order_id TYPE bigint,
    ADD COLUMN currency        char(3) NOT NULL DEFAULT 'TND',
    ADD COLUMN idempotency_key uuid    NOT NULL,
    ADD COLUMN failure_reason  text,
    ADD CONSTRAINT uq_payments_idempotency UNIQUE (idempotency_key),
    ADD CONSTRAINT chk_payments_currency CHECK (currency IN ('TND','EUR')),
    ADD CONSTRAINT chk_payments_status   CHECK (status IN ('pending','succeeded','failed'));
CREATE INDEX idx_payments_created_at ON payments.payments (created_at DESC);

------------------------------------------------------------------
-- auth : compte technique (clé d'API hachée) et journal des refus
------------------------------------------------------------------
ALTER TABLE auth.users
    ADD COLUMN api_key_hash text,
    ADD COLUMN is_service   boolean NOT NULL DEFAULT false;

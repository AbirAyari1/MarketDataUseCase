-- 006 — Localisation des clients (structure uniquement, aucune donnée).
-- La ville et le pays servent aux analyses de ventes par région et au trafic par pays.
ALTER TABLE orders.customers
    ADD COLUMN IF NOT EXISTS city       text,
    ADD COLUMN IF NOT EXISTS country    char(2) NOT NULL DEFAULT 'TN',
    ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE orders.customers
    ADD CONSTRAINT chk_customers_country CHECK (country ~ '^[A-Z]{2}$');
CREATE INDEX IF NOT EXISTS idx_customers_country ON orders.customers (country);

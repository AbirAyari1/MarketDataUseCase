-- 005 — Maintenance des partitions mensuelles de orders.orders
-- orders.ensure_partitions(from, months) crée les partitions manquantes (idempotent).
-- En production : appelée chaque mois par un job planifié (cron / pg_cron) pour créer M+1 et M+2
-- avant que les commandes n'arrivent, afin que la partition par défaut reste vide.

CREATE OR REPLACE FUNCTION orders.ensure_partitions(p_from date, p_months integer)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    m date := date_trunc('month', p_from)::date;
    created integer := 0;
    name text;
BEGIN
    FOR i IN 1..p_months LOOP
        name := format('orders_%s', to_char(m, 'YYYY_MM'));
        IF to_regclass('orders.' || name) IS NULL THEN
            EXECUTE format('CREATE TABLE orders.%I PARTITION OF orders.orders FOR VALUES FROM (%L) TO (%L)',
                           name, m, (m + interval '1 month')::date);
            created := created + 1;
        END IF;
        m := (m + interval '1 month')::date;
    END LOOP;
    RETURN created;
END $$;

-- Historique : 12 mois en arrière (la partition par défaut ne doit pas contenir de lignes de ces mois)
SELECT orders.ensure_partitions((date_trunc('month', now()) - interval '12 months')::date, 12);
-- Avenir : jusqu'à 3 mois en avance
SELECT orders.ensure_partitions(date_trunc('month', now())::date, 4);

GRANT EXECUTE ON FUNCTION orders.ensure_partitions(date, integer) TO orders_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA orders TO orders_svc;
GRANT SELECT ON ALL TABLES IN SCHEMA orders TO lake_reader;

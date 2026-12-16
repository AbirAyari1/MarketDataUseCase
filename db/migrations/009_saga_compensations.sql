-- 009 — Compensations Saga à reprendre (job de réconciliation du service Commandes).
-- Une ligne par commande dont le stock réservé doit être rendu sans que ce soit encore confirmé :
--   - le service Stock n'a pas répondu à la compensation (timeout, panne, circuit ouvert) ;
--   - ou la réservation elle-même a expiré côté client : elle a pu être écrite APRÈS la compensation,
--     qui a alors répondu « rien à rendre » (404). On revérifie donc pendant un délai de sécurité.
-- Écrite dans la même base que la commande : la promesse de compensation survit à un redémarrage du service.
CREATE TABLE IF NOT EXISTS orders.saga_compensations (
    order_id        bigint      PRIMARY KEY,
    reason          text        NOT NULL,
    attempts        integer     NOT NULL DEFAULT 0,
    last_error      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    done_at         timestamptz,
    outcome         text,
    CONSTRAINT chk_saga_comp_outcome CHECK (outcome IS NULL OR outcome IN ('released', 'nothing_reserved', 'needs_review'))
);
-- Le job ne lit que les lignes à traiter maintenant
CREATE INDEX IF NOT EXISTS idx_saga_comp_due ON orders.saga_compensations (next_attempt_at) WHERE done_at IS NULL;

GRANT SELECT, INSERT, UPDATE, DELETE ON orders.saga_compensations TO orders_svc;

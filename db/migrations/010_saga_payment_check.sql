-- 010 — Le job de réconciliation traite aussi les paiements à l'issue incertaine.
-- Cas : la requête de paiement est partie mais la réponse s'est perdue (timeout). Le client a peut-être payé.
-- La commande reste « pending » avec son stock réservé ; le job relit le paiement par sa clé d'idempotence :
--   payé → stock confirmé, commande paid ; refusé ou absent (après le délai de sécurité) → stock rendu, payment_failed.
ALTER TABLE orders.saga_compensations
    ADD COLUMN IF NOT EXISTS action text NOT NULL DEFAULT 'release_stock',
    ADD COLUMN IF NOT EXISTS payment_key uuid;
ALTER TABLE orders.saga_compensations
    ADD CONSTRAINT chk_saga_comp_action CHECK (action IN ('release_stock', 'check_payment'));
ALTER TABLE orders.saga_compensations DROP CONSTRAINT chk_saga_comp_outcome;
ALTER TABLE orders.saga_compensations
    ADD CONSTRAINT chk_saga_comp_outcome
    CHECK (outcome IS NULL OR outcome IN ('released', 'nothing_reserved', 'needs_review', 'paid', 'payment_failed'));

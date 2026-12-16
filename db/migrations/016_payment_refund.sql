-- 016 — Remboursement d'un paiement (statut refunded), pour corriger un client débité sur une commande en échec.
-- Cas réel trouvé par le contrôle de cohérence : commande 402010 (08/12/2026), paiement enregistré 0,4 s après que la
-- Saga l'eut déclaré « non envoyé » (version antérieure au traitement du paiement incertain). Rien n'est effacé :
-- le paiement garde son montant et sa date, et le remboursement est horodaté et motivé (piste d'audit).
ALTER TABLE payments.payments DROP CONSTRAINT chk_payments_status;
ALTER TABLE payments.payments
    ADD CONSTRAINT chk_payments_status CHECK (status IN ('pending', 'succeeded', 'failed', 'refunded')),
    ADD COLUMN IF NOT EXISTS refunded_at   timestamptz,
    ADD COLUMN IF NOT EXISTS refund_reason text,
    -- un remboursement est toujours daté et motivé, et seulement sur un paiement remboursé
    ADD CONSTRAINT chk_payments_refund CHECK (
        (status = 'refunded' AND refunded_at IS NOT NULL AND refund_reason IS NOT NULL)
        OR (status <> 'refunded' AND refunded_at IS NULL AND refund_reason IS NULL));

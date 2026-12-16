-- 017 — Cartes de test du paiement simulé (ADR-012) : le client tape un numéro de carte, le résultat dépend du numéro.
-- Numéros publics de test (ceux du mode test de Stripe), aucune vraie carte. Même pour eux, la base ne garde ni le
-- numéro complet ni rien qui permette de le retrouver hors de cette liste : son empreinte SHA-256 (pour le
-- retrouver), ses 4 derniers chiffres (pour l'afficher) et le résultat prévu.
-- Un numéro absent de la liste est refusé (CARD_UNKNOWN), comme un prestataire en mode test refuse une vraie carte.
CREATE TABLE IF NOT EXISTS payments.test_cards (
    card_sha256 char(64)    PRIMARY KEY,                 -- encode(sha256(numéro), 'hex'), numéro sans espaces
    last4       char(4)     NOT NULL,
    brand       text        NOT NULL,
    outcome     text        NOT NULL,
    label       text        NOT NULL,
    CONSTRAINT chk_test_cards_outcome CHECK (outcome IN ('succeeded', 'insufficient_funds', 'stolen'))
);

INSERT INTO payments.test_cards (card_sha256, last4, brand, outcome, label) VALUES
    (encode(sha256('4242424242424242'::bytea), 'hex'), '4242', 'visa', 'succeeded',          'Carte acceptée'),
    (encode(sha256('4000000000009995'::bytea), 'hex'), '9995', 'visa', 'insufficient_funds', 'Fonds insuffisants'),
    (encode(sha256('4000000000009979'::bytea), 'hex'), '9979', 'visa', 'stolen',             'Carte signalée volée')
ON CONFLICT (card_sha256) DO NOTHING;

-- Lecture seule pour le service Paiement : la liste des cartes de test n'est pas modifiable par l'API.
GRANT SELECT ON payments.test_cards TO payments_svc;

-- Piste d'audit du paiement : les 4 derniers chiffres seulement (jamais le numéro complet).
ALTER TABLE payments.payments ADD COLUMN IF NOT EXISTS card_last4 char(4);

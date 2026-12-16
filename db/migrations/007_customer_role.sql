-- 007 — Rôle « customer » (précision du sujet sur le périmètre de l'authentification).
-- Les clients consultent le catalogue sans compte ; ils se connectent (login → JWT) seulement pour commander.
-- Droits : lire le catalogue, créer une commande, lire uniquement leurs propres commandes.

-- Référentiel des rôles RBAC (donnée de structure, comme les 5 rôles existants)
INSERT INTO auth.roles (name, description)
SELECT 'customer', 'Client de la boutique : catalogue, ses commandes uniquement'
WHERE NOT EXISTS (SELECT 1 FROM auth.roles WHERE name = 'customer');

-- Lien compte ↔ fiche client. Lien applicatif vers auth.users.id (pas de FK entre schémas de services,
-- comme product_id) ; unique : un compte = une fiche client. NULL pour les clients sans compte en ligne.
ALTER TABLE orders.customers
    ADD COLUMN IF NOT EXISTS user_id integer;
ALTER TABLE orders.customers
    ADD CONSTRAINT uq_customers_user_id UNIQUE (user_id);

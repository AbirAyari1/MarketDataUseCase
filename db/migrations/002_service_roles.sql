-- 002 — Un rôle PostgreSQL par service : chaque service ne voit que son schéma.
-- Les rôles eux-mêmes (et leurs mots de passe lus dans .env) sont créés par db/migrate.py avant ce fichier.

REVOKE ALL ON SCHEMA orders, inventory, payments, auth FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- service Commandes
GRANT USAGE ON SCHEMA orders TO orders_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA orders TO orders_svc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA orders TO orders_svc;

-- service Stock
GRANT USAGE ON SCHEMA inventory TO inventory_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA inventory TO inventory_svc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA inventory TO inventory_svc;

-- service Paiement
GRANT USAGE ON SCHEMA payments TO payments_svc;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA payments TO payments_svc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA payments TO payments_svc;

-- service Auth
GRANT USAGE ON SCHEMA auth TO auth_svc;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA auth TO auth_svc;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA auth TO auth_svc;

-- chaque rôle cherche d'abord dans son propre schéma
ALTER ROLE orders_svc    SET search_path = orders;
ALTER ROLE inventory_svc SET search_path = inventory;
ALTER ROLE payments_svc  SET search_path = payments;
ALTER ROLE auth_svc      SET search_path = auth;

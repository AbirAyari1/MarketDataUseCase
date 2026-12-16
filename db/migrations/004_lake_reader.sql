-- 004 — Rôle d'extraction du Data Lake (ingestion batch, volet 2).
-- Lecture seule sur les schémas métier, jamais sur auth (mots de passe, comptes).
-- Ce n'est pas un microservice : c'est la plateforme data qui extrait, en lecture, comme le ferait
-- un réplica analytique. Les services, eux, restent isolés (002_service_roles.sql).
GRANT USAGE ON SCHEMA orders, inventory, payments TO lake_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA orders, inventory, payments TO lake_reader;
ALTER ROLE lake_reader SET default_transaction_read_only = on;

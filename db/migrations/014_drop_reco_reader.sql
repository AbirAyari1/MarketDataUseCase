-- 014 — Suppression du rôle reco_reader (créé par la migration 008 sur les bases déjà installées).
-- Le service Recommandations ne lit plus la base du service Commandes : il appelle son API
-- (GET /v1/purchases/snapshot, compte technique reco-svc, rôle applicatif service_account). ADR-008.
-- DROP OWNED retire ses droits (il ne possède aucun objet), puis le rôle disparaît : plus aucun accès possible.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'reco_reader') THEN
        EXECUTE 'DROP OWNED BY reco_reader';
        EXECUTE 'DROP ROLE reco_reader';
    END IF;
END $$;

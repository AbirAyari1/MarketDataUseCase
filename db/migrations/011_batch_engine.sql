-- 011 — Moteur batch (ordonnanceur) : historique des exécutions des traitements par lots.
-- Schéma et rôle dédiés comme pour chaque service ; batch_svc ne voit que ce schéma (les jobs eux-mêmes
-- se connectent avec le rôle de leur domaine : orders_svc pour les partitions, lake_reader pour le Lakehouse…).
CREATE SCHEMA IF NOT EXISTS batch;
REVOKE ALL ON SCHEMA batch FROM PUBLIC;

CREATE TABLE IF NOT EXISTS batch.job_runs (
    id          bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id      text        NOT NULL,
    trigger     text        NOT NULL,              -- schedule, catchup, manual:<user>, after:<job>, retry
    attempt     integer     NOT NULL DEFAULT 1,
    status      text        NOT NULL DEFAULT 'running',
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    duration_s  numeric(10, 1),
    exit_code   integer,
    message     text,                              -- dernière ligne utile de la sortie, ou motif du refus
    log_file    text,
    CONSTRAINT chk_job_runs_status CHECK (status IN ('running', 'succeeded', 'failed', 'timeout', 'skipped'))
);
-- « dernière exécution de chaque job » et « dernier succès » : lus à chaque tour de l'ordonnanceur
CREATE INDEX IF NOT EXISTS idx_job_runs_job_started ON batch.job_runs (job_id, started_at DESC);

GRANT USAGE ON SCHEMA batch TO batch_svc;
GRANT SELECT, INSERT, UPDATE ON batch.job_runs TO batch_svc;
ALTER ROLE batch_svc SET search_path = batch;

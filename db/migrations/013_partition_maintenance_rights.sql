-- 013 — Le job partition-maintenance doit pouvoir créer des partitions.
-- orders_svc n'est pas propriétaire de orders.orders et n'a pas CREATE sur le schéma : le job ne réussissait que
-- parce qu'il n'avait rien à créer (partitions présentes jusqu'à juin 2027 ; échec à partir d'avril 2027).
-- SECURITY DEFINER : la fonction s'exécute avec les droits de son propriétaire ; orders_svc reçoit le droit de
-- l'appeler, pas celui de créer des tables. search_path figé et EXECUTE retiré à PUBLIC : règles d'usage.
ALTER FUNCTION orders.ensure_partitions(date, integer) SECURITY DEFINER SET search_path = pg_catalog, pg_temp;
REVOKE EXECUTE ON FUNCTION orders.ensure_partitions(date, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION orders.ensure_partitions(date, integer) TO orders_svc;

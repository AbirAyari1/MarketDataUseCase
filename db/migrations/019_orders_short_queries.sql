-- 019 — Service Commandes : pas de requête parallèle.
-- Ce service enchaîne des requêtes courtes. Sous Windows, lancer les processus parallèles de PostgreSQL coûte bien plus
-- que le travail partagé : compter les commandes (total de la liste) prenait 500 ms avec, 50 ms sans. Le total reste exact.
-- Le pipeline et les autres rôles gardent le réglage du serveur. Pris en compte à l'ouverture de chaque connexion.
ALTER ROLE orders_svc SET max_parallel_workers_per_gather = 0;

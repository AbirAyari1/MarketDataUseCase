-- 008 — (historique) Rôle reco_reader du service Recommandations : lecture directe de orders.orders et order_items.
-- Retiré : un service ne lit jamais les données d'un autre, il appelle son API. Les achats viennent désormais de
-- GET /v1/purchases/snapshot du service Commandes (ADR-008). Le rôle n'est plus créé par db/migrate.py ;
-- la migration 014 le supprime des bases où il existait. Fichier gardé vide pour la suite des numéros.
SELECT 1;

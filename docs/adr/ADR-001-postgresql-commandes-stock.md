# ADR-001 — PostgreSQL pour les commandes, le stock, les paiements et l'authentification

**Statut** : acceptée · **Volet** : 1 (stockage) · **Date** : 15/11/2026

## Contexte
Commandes, réservations de stock et paiements doivent être **toujours exacts** : vendre une pièce unique
(vase de Sejnane, bracelet berbère) deux fois est inacceptable. Une commande et ses lignes doivent être
écrites **en entier ou pas du tout**. Volume visé : quelques millions de commandes/an, pics x10 (soldes).
Contrainte projet : tout en local, sans Docker, PostgreSQL 18 déjà installé.

## Options
| Option | Pour | Contre |
|---|---|---|
| **PostgreSQL** | ACID, contraintes (FK, CHECK), `SELECT … FOR UPDATE`, partitionnement natif, rôles par schéma | Montée en charge en écriture d'abord verticale |
| MongoDB | Schéma souple, réplication simple | Transactions multi-documents plus lourdes, pas de FK, moins naturel pour des montants et des quantités contrôlés |
| Cassandra | Écritures massives, disponibilité (AP) | Cohérence à terme : un stock « exact avec un peu de retard » permet la survente |

## Décision
**PostgreSQL**, choix **CP** du théorème CAP : en cas de partition réseau, on préfère refuser une commande
plutôt que de vendre un stock qui n'existe plus. Organisation :
- **un serveur, un schéma et un rôle par service** (schémas métier en troisième forme normale) :
  un service ne peut pas lire les tables d'un autre (vérifié : `permission denied for schema inventory`) ;
- intégrité : FK dans un même schéma, `CHECK` sur quantités et montants (`reserved <= quantity`, `total_cents >= 0`) ;
- **transactions** : commande + lignes + clé d'idempotence dans une seule transaction ; réservation de stock
  tout-ou-rien avec verrous `FOR UPDATE` pris dans un ordre fixe (pas d'interblocage) ;
- **partitionnement** de `orders.orders` par mois (`created_at`) + fonction `orders.ensure_partitions()` ;
- **index** guidés par les écrans : `(status, created_at DESC)`, `(customer_id)`, `order_items(product_id)`,
  index partiel des stocks bas. Mesures dans `docs/explain-results.txt` (ex. 44 ms → 0,35 ms). Pas de
  requête parallèle pour ce service : liste des commandes de 649 à 24 ms (migration 019).

## Conséquences
- Pas de FK entre services : `product_id` et `order_id` sont des **liens applicatifs** vérifiés par le code
  (le service Commandes vérifie le produit auprès du Catalogue avant d'écrire).
- La clé primaire de `orders` devient `(id, created_at)` (contrainte du partitionnement) ; l'unicité de la clé
  d'idempotence est portée par une table dédiée `orders.idempotency_keys`.
- Sauvegarde : `pg_dump` quotidien testé par restauration (`docs/backup-restore-report.md`, contenu identique). En
  production : archivage WAL pour la restauration à un instant donné, réplicas et bascule (ADR-015).
- **Testé sous charge** (`docs/load-test-report.md`) : 400 acheteurs simultanés pour 100 pièces, aucune survente.
- **Plan B / croissance** : serveur plus puissant, puis réplicas en lecture (dashboard, BI), puis découpage
  d'un schéma vers son propre serveur — le découpage par rôle et par schéma rend cette séparation directe.

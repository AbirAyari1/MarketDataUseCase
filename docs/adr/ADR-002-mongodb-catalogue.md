# ADR-002 — MongoDB pour le catalogue artisanal, exposé en GraphQL

**Statut** : acceptée · **Volets** : 1 et 3 · **Date** : 15/11/2026

## Contexte
Les pièces artisanales n'ont pas les mêmes caractéristiques : diamètre et motif pour la poterie, nœuds/m²
pour un kilim, pointure pour des babouches, poids et métal pour un bijou, acidité pour l'huile d'olive.
Le catalogue est surtout **lu** (boutique, tableau de bord, commandes qui lisent les prix) et modifié par
l'équipe catalogue. Chaque écran a besoin de champs différents.

## Options
| Option | Pour | Contre |
|---|---|---|
| **MongoDB (document)** | Champ `attributes` libre par produit, index texte (recherche), lecture rapide d'un document entier | Pas de FK, pas de jointure avec PostgreSQL |
| PostgreSQL + JSONB | Une seule base, contraintes | Mélange le catalogue avec les données transactionnelles ; le service catalogue dépendrait du serveur des commandes |
| PostgreSQL EAV (table attribut/valeur) | Relationnel pur | Requêtes complexes et lentes, schéma illisible |

## Décision
**MongoDB**, collection `catalog` : schéma souple, cohérence forte sur un document (un produit = un document).
- `product_id` **entier** attribué par un compteur atomique (`counters`, `$inc`) : c'est la clé partagée avec
  `order_items.product_id` et `stock.product_id` dans PostgreSQL. Prix en **centimes** dans les deux bases.
- Index : unique sur `product_id`, `(category, status)`, texte sur `(name, description)` en français.
- **API GraphQL** (Strawberry) plutôt que REST pour ce service : l'écran demande exactement les champs
  qu'il affiche ; le champ `availableStock` n'appelle l'API Stock **que s'il est demandé**.

**CAP/BASE** : le catalogue privilégie la **disponibilité** (lu par toute la boutique) avec une cohérence forte sur
un document. Le stock affiché, lu dans PostgreSQL au moment de la requête, reste la seule valeur qui doit être exacte.

## Conséquences
- Aucune contrainte entre MongoDB et PostgreSQL : le service Commandes vérifie l'existence et le statut
  (`ACTIVE`) du produit via GraphQL avant d'enregistrer la commande ; il **relit le prix** au lieu de le
  recevoir du client.
- Création d'un produit = document MongoDB + ligne de stock (API Stock). Si l'appel au Stock échoue, le
  document est supprimé (**compensation**) : pas de produit vendable sans stock.
- **CRUD GraphQL complet** : `createProduct`, `product`/`products`, `updateProduct`, `archiveProduct`,
  `restoreProduct` (remise en vente, ajout du 16/12/2026), `deleteProduct`. **Un produit déjà commandé n'est jamais supprimé, il est archivé** (`status: inactive`) : les
  anciennes commandes gardent un lien valide. `deleteProduct` (ajout du 11/12/2026) :
  1. archive d'abord le produit : plus aucune commande ne peut le viser pendant la suppression ;
  2. demande au service Commandes s'il a été commandé (`GET /v1/products/{id}/usage`, compte `catalog-svc`,
     route absente de la gateway) : le Catalogue ne lit jamais la base des commandes ;
  3. commandé → s'arrête là, réponse `ARCHIVED` ; sinon → stock supprimé par l'API Stock
     (`DELETE /v1/stock/{id}`, refusé s'il existe une réservation), photo retirée de S3, document supprimé, `DELETED`.
  Commandes injoignable → erreur, le produit reste archivé (état sûr) ; on relance la suppression plus tard.
  Cas limite prévu : une commande dont le Catalogue a validé le produit quelques millisecondes avant l'archivage
  peut encore s'enregistrer ; sa réservation échoue alors (stock supprimé → 404) et la commande est annulée.
  Le `product_id` n'est jamais réattribué (le compteur ne recule pas). Sauvegarde : export JSON étendu (testé par restauration avec le reste de la plateforme).
- Plan B : si le catalogue dépasse un nœud, sharding MongoDB sur `product_id`.

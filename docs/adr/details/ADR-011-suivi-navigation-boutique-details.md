# ADR-011 — Suivi de navigation de la boutique (clickstream réel)

> Version détaillée de l'ADR-011 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 3 (plateforme) et 4 (temps réel) · **Date** : 16/12/2026

## Contexte
Le topic `clickstream-events` n'était alimenté que par le simulateur (`data/producer/simulator.py`). La vraie boutique
Angular gardait le panier dans le navigateur sans rien signaler. Conséquences :
- un panier rempli à la main n'était jamais vu par Spark, donc jamais détecté comme **abandonné** ;
- le trafic par minute et l'entonnoir du Lakehouse (`consumption/funnel_daily`) ne mesuraient que des visiteurs simulés.

## Décision
- **Une route publique `POST /v1/events/clicks`**, contrat `contracts/openapi/clickstream.v1.yaml`, servie par le
  **service Catalogue**. Elle publie dans `clickstream-events`, avec `session_id` comme clé et le schéma
  `contracts/events/click_event.json`, inchangé.
- **Pourquoi le Catalogue** :
  - il connaît les produits : il **complète** l'événement avec la catégorie et le prix lus dans MongoDB ;
  - il **refuse** un produit inconnu ou retiré de la vente (404) ;
  - le navigateur ne peut donc pas injecter un faux prix dans les statistiques ;
  - pas de neuvième processus à lancer, superviser et sécuriser.
- **Rien n'est cru sur parole** :
  - l'heure de l'événement est celle du serveur, donc une horloge de poste fausse ne décale pas les fenêtres Spark ;
  - un champ en trop (`price_cents`, `customer_id`…) est refusé (400), pas ignoré.
- **Gateway** :
  - route publique en POST seul (GET → 403) ;
  - limite propre de **5 événements/s par adresse IP**, rafale de 20 (zone `clicks`) ;
  - un jeton faux donne toujours 401.
- **Interface** (`ui/src/app/core/tracking.service.ts`) :
  - le catalogue envoie `page_view` et `search` ;
  - la fiche produit envoie `product_view` ;
  - le panier envoie `add_to_cart` et `remove_from_cart` ;
  - le bouton « Commander » envoie `checkout_started` ;
  - une commande payée envoie `purchase`.
- **Livraison au mieux** (`publish`, sans accusé), pas d'outbox :
  - un clic perdu si Kafka est arrêté fausse une statistique, pas une commande ;
  - l'outbox (ADR-010) suppose une transaction en base, et un clic n'en a pas ;
  - la boutique ne dépend jamais du suivi : une erreur est ignorée côté navigateur.
- **Alerte « panier abandonné »** : son identifiant devient `abandoned_cart:<session>:<début de session>`.
  - Un même visiteur réel peut abandonner deux paniers dans sa visite. L'ancien identifiant (session seule) faisait ignorer la seconde alerte.
  - L'identifiant reste déterministe, donc un batch rejoué ne crée pas de doublon.
  - L'état des requêtes Spark n'est pas modifié, donc les checkpoints restent valables.

## Données personnelles (RGPD)
- **Minimisation** :
  - aucun jeton n'est envoyé (route publique de l'intercepteur) ;
  - `customer_id` et `country` restent **toujours vides** pour la boutique ;
  - le `session_id` est un UUID tiré au hasard par le navigateur, sans lien avec le compte.
  - Le clickstream ne permet donc pas, seul, de retrouver une personne.
- **Durée** : l'identifiant de visite est renouvelé après 30 min d'inactivité et après chaque achat.
- **Équipe interne non suivie** : les comptes catalogue, logistique, analyste et admin n'envoient rien.
- **Texte libre** : la recherche (`search_query`) est limitée à 100 caractères. Un visiteur pourrait y taper une donnée personnelle. Le texte part dans le Data Lake (zone raw), il est donc à traiter comme les autres données brutes (accès restreint, durée de conservation).
- **Consentement** : non géré dans ce prototype.
  - En production, la mesure d'audience doit soit rester dans le cadre de l'exemption de consentement de la CNIL (finalité strictement statistique, pas de recoupement, durée limitée), soit passer par un bandeau de consentement.
  - Le recoupement d'un panier abandonné avec un client pour le relancer par e-mail exigerait un consentement explicite.

## Conséquences
- Un panier rempli à la main est détecté comme abandonné après 2 minutes sans activité (`ABANDON_GAP`, 30 min en production), plus le watermark des clics (`CLICK_WATERMARK`, 30 s) : l’alerte sort environ 2 min 30 après le dernier clic, à condition qu’un autre visiteur clique ensuite (le watermark avance avec l’heure des événements, pas avec l’horloge).
- **Limite connue (event time)** : Spark ne ferme une session qu'une fois le watermark passé.
  - Le watermark avance avec les événements suivants, de n'importe quel visiteur.
  - Sans autre trafic, la dernière session attend.
  - Pour une démonstration à une seule personne, il faut naviguer dans une fenêtre privée, ou lancer le simulateur en parallèle.
- **Retraits du panier** : la requête Spark `abandoned_carts` calcule le contenu du panier comme **ajouts − retraits** (`remove_from_cart` en négatif), en articles comme en valeur.
  - Un panier vidé à la main n'est pas signalé.
  - Un panier allégé est signalé avec ce qu'il contient encore.
  - Le signe est porté par la valeur additionnée, pas par une colonne de plus : l'état Spark garde la même forme (une somme d'entiers par colonne), donc le checkpoint existant reste valable, sans relecture de Kafka ni session perdue.
  - Une nouvelle colonne d'état, elle, aurait imposé un checkpoint neuf.
- Les événements de la boutique et du simulateur se mélangent dans le même topic. Ils ne se distinguent que par `customer_id` (vide pour la boutique, renseigné pour le simulateur).

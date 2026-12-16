# ADR-008 — Recommandations « achetés ensemble » : graphe Neo4j alimenté par l'API Commandes et Kafka

> Version détaillée de l'ADR-008 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : bonus (stockage NoSQL + temps réel) · **Date** : 08/12/2026 · **Révisée** : 11/12/2026 (chargement par API, voir la section dédiée)

## Contexte
La fiche produit doit proposer « Les clients qui ont acheté ceci ont aussi acheté… ». La question posée
aux données est une question de **relations** : quels produits sont reliés à celui-ci, et avec quelle force.
Neo4j fait partie des technologies citées par le sujet. Contraintes : tout en local sous Windows sans Docker,
~16 Go de RAM dont ~2 Go déjà pris par Spark, et RGPD (le DPO doit pouvoir valider sans réserve).

## Décision
- **Neo4j 5.26 LTS Community** (dernière version compatible avec le Java 17 déjà installé pour Kafka et Spark),
  limité à 256 Mo de tas + 64 Mo de cache de pages, écoute sur 127.0.0.1 uniquement, rapport d'usage désactivé.
- Un **service Recommandations** (port 8007), même socle que les autres (`market_common` : logs JSON, métriques,
  erreurs communes, JWT/RBAC), derrière la gateway.
- **Modèle de graphe** : `(:Product)-[:BOUGHT_WITH {orders, weight}]->(:Product)`, une relation par paire.
  **Aucun client dans le graphe** : on relie des produits par des commandes communes ; savoir *qui* a acheté
  n'apporte rien à cette recommandation.
- **Score** : similarité cosinus sur des comptages pondérés par l'ancienneté (demi-vie 7 jours, réglable) :
  `score(A,B) = w(A,B) / √(w(A)·w(B))`. Le dénominateur retire l'effet « produit populaire » (sinon l'huile
  d'olive, achetée avec tout, serait recommandée partout) ; la demi-vie fait suivre les tendances récentes.
  Une paire n'est proposée qu'à partir de 3 commandes communes (évite les coïncidences).
- **Alimentation en deux temps** :
  1. chargement complet au démarrage (ou `POST /v1/recommendations/rebuild`, admin) **par l'API du service
     Commandes** (`GET /v1/purchases/snapshot`, compte technique `reco-svc`) : ~6,5 s pour 200 000 commandes
     (export de 6,9 Mo en ~2 s, agrégation des paires en Python, remplacement dans une seule transaction Neo4j) ;
  2. puis **flux Kafka** `order-events` (événements `order_paid`) : chaque achat est dans le graphe en
     moins d'une seconde.
- **Contrat d'événement** : ajout d'un champ optionnel `items` (product_id, quantity) à `order_event`. Ajout
  compatible : Spark lit un schéma explicite et ignore le champ, donc `schema_version` reste 1.

## Révision du 11/12/2026 : les achats passent par l'API Commandes
**Règle** : un service ne lit jamais les données d'un autre, il appelle son API. La première version lisait
directement `orders.orders` et `orders.order_items` avec un rôle PostgreSQL `reco_reader` (droits par colonne,
lecture seule). Même restreint, c'était un couplage au schéma d'un autre service : renommer une colonne ou
partitionner autrement la table cassait les Recommandations sans que le service Commandes le sache.

**Décision** :
- Nouvelle route du service Commandes `GET /v1/purchases/snapshot` (contrat `orders.v1.yaml`, tag `purchases`) :
  rôle `service_account` exigé, **absente de la gateway** (404 via :8090), appel de service à service seulement.
- Le service Recommandations l'appelle avec le compte technique `reco-svc` (clé `RECO_SVC_API_KEY`, JWT court
  obtenu auprès du service Auth) et le client résilient commun (timeout 60 s, un nouvel essai, circuit breaker).
- Le rôle `reco_reader` est supprimé (migration 014) ; la migration 008 n'a plus d'effet sur une base neuve.
- Résultat vérifié : même graphe qu'avant au chiffre près (62 produits, 865 paires, scores identiques),
  6,5 s au lieu de ~5 s.

| Option écartée | Pourquoi non |
|---|---|
| Garder `reco_reader` en le justifiant | Contraire à la règle d'isolement ; le schéma `orders` deviendrait un contrat implicite |
| Pagination par curseur | Une transaction par page : une commande payée entre deux pages serait comptée deux fois ou oubliée. À envisager au-delà de quelques millions de commandes, avec une colonne `paid_at` comme frontière |
| Faire calculer les paires par le service Commandes | Met la logique de recommandation (demi-vie, paires) dans un service qui n'en est pas responsable |
| Recharger en relisant tout le topic Kafka | La rétention du topic ne garantit pas l'historique complet ; les commandes anciennes n'ont pas le champ `items` |

## Alternatives écartées
| Option | Pourquoi non |
|---|---|
| Requête SQL d'auto-jointure à chaque affichage | Mesuré sur le poste : **368 ms** pour une fiche (comptage brut, sans pondération ni cosinus), contre **10 ms** de bout en bout pour l'API sur le graphe ; et la charge tombe sur la base des commandes à chaque visite |
| Table de paires précalculée dans PostgreSQL | Possible pour « achetés ensemble » seul, mais chaque extension (même région, même artisan, 2 sauts) devient une nouvelle requête récursive ; en graphe c'est un motif de plus |
| Filtrage collaboratif par client (matrice clients × produits) | Exige de stocker l'historique par client hors de PostgreSQL : donnée personnelle de plus, pour un gain faible avec 128 clients |
| Job Spark (FP-Growth) | Ajoute une 2ᵉ application Spark : la RAM du poste ne le permet pas (on n'en lance jamais deux) |
| Neo4j 2025.x | Exige Java 21 : une 2ᵉ JVM à installer et à maintenir pour Kafka/Spark |

## Garanties de cohérence
- **Ni oubli ni double comptage** entre chargement et flux : le service Commandes lit les achats dans une seule
  transaction `REPEATABLE READ` et renvoie l'heure de cette photo (`snapshot_at`), enregistrée dans le graphe ;
  le consommateur ignore les commandes payées avant cette heure. L'export tient en **une seule réponse** pour
  garder cette photo unique (une pagination ouvrirait une transaction par page). Pendant un rechargement, le consommateur est en pause (verrou partagé).
  Limite connue : une commande payée dans les quelques millisecondes qui séparent son commit de l'horodatage
  de son événement peut être comptée deux fois ou pas du tout. C'est sans effet visible sur un score, et le
  prochain rechargement corrige l'écart.
- **Effet exactly-once sur le flux** : offset validé après l'écriture Neo4j (au moins une fois), et écriture
  idempotente (nœud `:Purchase` par commande, vérifié dans la même transaction).
- **Dégradation contrôlée** : Neo4j en panne → circuit breaker, 503 au format commun ; la fiche produit
  s'affiche sans le bloc ; le consommateur garde le message et reprend au retour de Neo4j (lag visible).

## RGPD
- Aucune donnée personnelle dans Neo4j (ni client, ni email, ni montant) : minimisation (art. 5.1.c).
- Le service n'a **aucun accès PostgreSQL**. L'export du service Commandes ne contient que, par commande achetée,
  son numéro, sa date et ses produits : ni client, ni montant (contrat `PurchasesSnapshot`). C'est le service
  Commandes, propriétaire des données, qui décide de ce qui sort de son schéma.
- L'événement Kafka contient déjà `customer_id` ; le service ne le lit pas et ne le stocke pas.
- Conséquence : le droit à l'effacement (art. 17) n'a rien à effacer dans Neo4j ; un compteur agrégé ne
  permet pas de retrouver une personne (61 produits, 200 000 commandes).

## Conséquences
- +1 JVM (377 Mo mesurés) : sur le poste, lancer la plateforme avec `-NoStreaming` si la RAM manque.
- Données de démonstration : les anciennes commandes du jeu de test ont des paniers tirés au hasard,
  donc sans signal. Le simulateur crée désormais des paniers avec affinité de catégorie (`--affinity`,
  0,7 par défaut) ; la demi-vie fait ressortir ces achats récents.
- Pistes : recommandations par région ou artisan (nouveaux types de relation), « vus ensemble » à partir
  du clickstream, mesure du taux de clic sur le bloc (événement `recommendation_click`).

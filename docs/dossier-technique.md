# Dossier technique — Made in Tunisia, plateforme data e-commerce

**Projet final** · Mastère Spécialisé Data & Generative AI Engineering (Efrei) · Bloc 1 — Fondations techniques
**Équipe** : Abir AYARI et Mohamed Aziz BEN SALEM · **Version** : 1.0 du 16/12/2026

---

## Sommaire

1. Résumé
2. Contexte, besoins et contraintes
3. Architecture cible
4. Volet 1 — Stockage des données (SQL & NoSQL)
5. Volet 2 — Data Lake & Lakehouse
6. Volet 3 — Plateforme scalable & API
7. Volet 4 — Traitement temps réel
8. Les cinq onglets et l'origine de leurs données
9. Sécurité et données personnelles (RGPD)
10. Tests, qualité et intégration continue
11. Difficultés rencontrées et arbitrages
12. Écarts avec le sujet, simplifications assumées
13. Limites connues et suites
14. Guide d'utilisation
Annexe A — Index des ADR · Annexe B — Index des contrats d'API · Annexe C — Matrice des droits

---

## 1. Résumé

Le sujet décrit **Market**, un acteur fictif du e-commerce. Nous l'avons incarné par **Made in Tunisia**, une
boutique en ligne d'artisanat tunisien (poterie de Nabeul, kilims de Kairouan, bois d'olivier de Sfax, bijoux de
Djerba), avec trois entrepôts : Tunis, Sfax et Nabeul. Le jeu de données compte environ 204 000 commandes,
405 000 lignes de commande, 450 clients et 63 produits.

La plateforme livrée couvre les quatre volets du Bloc 1 :

| Volet | Ce qui est livré |
|---|---|
| 1. Stockage | PostgreSQL 18 (un schéma et un rôle par service, partitionnement mensuel, index mesurés, sauvegarde restaurée et vérifiée), MongoDB pour le catalogue, Neo4j en bonus |
| 2. Data Lake | Delta Lake sur stockage objet S3 (SeaweedFS), 4 zones raw → staging → curated → consumption, qualité et quarantaine, pseudonymisation, catalogue de données, time-travel |
| 3. Plateforme & API | 8 services FastAPI, API REST et GraphQL écrites d'abord en contrat et versionnées `/v1`, gateway NGINX avec JWT et RBAC, Saga, idempotence, outbox, timeout, retry, circuit breaker, bulkhead, Prometheus, Grafana, OpenTelemetry et Jaeger |
| 4. Temps réel | Kafka 4.4 et Spark 4.2 Structured Streaming : fenêtres, watermark, état, checkpoint, exactly-once, 7 types d'alertes, suivi du débit et du lag |

Une interface Angular présente les cinq onglets du sujet. **Tous les chiffres affichés viennent des bases, des API
et du flux Kafka**, jamais d'une valeur écrite à la main. Les choix sont argumentés dans 14 fiches de décision
(ADR, annexe A).

---

## 2. Contexte, besoins et contraintes

### 2.1 Le besoin métier

L'équipe de Made in Tunisia doit pouvoir, depuis une seule application :

- voir les ventes de la journée en direct, et être alertée d'une rupture, d'une fraude ou d'un panier abandonné ;
- suivre les commandes des clients et leur statut ;
- gérer le catalogue, dont les produits n'ont pas tous les mêmes caractéristiques (dimensions d'un vase, taille
  d'un kilim, matière d'un bijou) ;
- surveiller le remplissage des entrepôts ;
- vérifier que la plateforme fonctionne.

Les **pièces uniques** rendent l'exactitude du stock critique. Vendre deux fois le même vase de Sejnane est
inacceptable : ce besoin guide le choix de PostgreSQL pour les commandes et le stock (ADR-001).

### 2.2 Les contraintes du poste

Le prototype tourne sur **un seul poste Windows 11, avec environ 16 Go de mémoire, sans Docker**. Ces contraintes
ont pesé sur plusieurs choix, et nous les avons gardées visibles dans les ADR :

| Contrainte | Conséquence |
|---|---|
| Pas de Docker | Exécutables natifs et scripts PowerShell (ADR-014). SeaweedFS à la place de MinIO, qui ne publie plus de binaires (ADR-004) |
| ~16 Go de mémoire | Jamais deux applications Spark en même temps, d'où un ordonnanceur à file unique (ADR-009). Neo4j limité à 256 Mo |
| Port 8080 déjà pris | Gateway sur 8090, SeaweedFS reconfiguré |
| Poste éteint la nuit | Rattrapage des traitements manqués au démarrage (ADR-009) |

---

## 3. Architecture cible

### 3.1 Vue d'ensemble en cinq couches

```
 CONSOMMATEURS     Interface Angular (5 onglets) · Grafana · Jaeger · équipes BI (zone consumption)
                                   │
 SERVICES & API    API gateway NGINX :8090 — JWT vérifié, limitation de débit, seule porte d'entrée
                   ├─ auth :8005      JWT, rôles (REST)
                   ├─ orders :8001    commandes, Saga (REST)
                   ├─ inventory :8002 stock, entrepôts (REST)
                   ├─ payment :8003   paiements (REST)
                   ├─ catalog :8004   produits (GraphQL) + suivi des clics (REST)
                   ├─ dashboard :8006 indicateurs, alertes, santé (REST)
                   ├─ recommendation :8007 « achetés ensemble » (REST, bonus)
                   └─ batch-engine :8008 traitements par lots (REST)
                                   │
 STOCKAGE          PostgreSQL 18 « Market » : un schéma + un rôle par service (orders partitionné par mois)
                   MongoDB (catalogue) · Neo4j (graphe, bonus) · schéma analytics (résultats Spark)
                   Lakehouse Delta sur S3 SeaweedFS : raw → staging → curated → consumption
                                   │
 INGESTION &       Kafka 4.4 (order-events, clickstream-events, stock-events), alimenté par l'outbox
 STREAMING         Spark Structured Streaming : fenêtres, watermark, état, checkpoint → analytics + raw
                                   │
 SOURCES           commandes, paiements, mouvements de stock, clics de la boutique, simulateur de charge
```

### 3.2 Le parcours d'une commande

1. Le client clique sur « Commander ». L'interface appelle `POST /api/v1/orders` avec un JWT et un en-tête
   `Idempotency-Key`.
2. La gateway vérifie le jeton (sinon 401), puis transmet au service Commandes, qui vérifie le rôle (sinon 403).
3. Le service Commandes relit les prix dans le Catalogue (GraphQL), enregistre la commande et ses lignes **en une
   transaction**, avec l'événement `order_created` dans sa table outbox.
4. Il réserve le stock (service Stock, tout ou rien), puis demande le paiement (service Paiement).
5. Paiement accepté : le stock est confirmé, la commande passe en `paid`. Paiement refusé : le stock est rendu
   (compensation de la Saga), la commande passe en `payment_failed`.
6. Le relais outbox publie les événements dans Kafka. Spark les compte dans des fenêtres d'une minute, met à jour
   le tableau de bord et lève les alertes ; il les écrit aussi dans la zone raw du lake.
7. Chaque nuit, le pipeline batch transforme ces données jusqu'à la zone consumption.

### 3.3 Principes d'architecture

- **Un service possède ses données.** Il ne lit jamais les tables d'un autre : il appelle son API. PostgreSQL
  l'impose, car chaque service n'a de droits que sur son schéma (`permission denied for schema inventory`).
- **Pas de clé étrangère entre services.** `product_id` et `order_id` sont des liens vérifiés par le code. Seul le
  service qui possède un identifiant peut le faire exister ailleurs (ADR-006).
- **Contrat d'abord.** Chaque API a son contrat OpenAPI ou GraphQL dans `contracts/`, et chaque événement Kafka son
  schéma JSON.
- **Le temps réel là où l'attente se paie.** Le streaming sert la logistique, la fraude et l'exploitation ; le
  catalogue reste une API directe, et les analyses de fond passent par le batch (ADR-007).

---

## 4. Volet 1 — Stockage des données (SQL & NoSQL)

### 4.1 Choix des moteurs

| Données | Moteur | Pourquoi (ADR) |
|---|---|---|
| Commandes, stock, paiements, comptes | **PostgreSQL 18** | Exactitude (ACID), contraintes, verrous ; choix **CP** du théorème CAP : mieux vaut refuser une commande que vendre un stock inexistant (ADR-001) |
| Catalogue | **MongoDB** | Les produits n'ont pas les mêmes caractéristiques (`attributes` variable), cohérence forte sur un document, lecture par toute la boutique (ADR-002) |
| Recommandations (bonus) | **Neo4j** | La question posée est une question de relations entre produits : 10 ms par fiche contre 368 ms en SQL (ADR-008) |
| Analytique | **Delta Lake** | Historique, transactions, time-travel (ADR-004, volet 2) |

Options écartées : MongoDB pour les commandes (transactions multi-documents plus lourdes, pas de clé étrangère),
Cassandra (cohérence à terme, qui permettrait de vendre deux fois une pièce unique), PostgreSQL JSONB pour le
catalogue (mélangerait le catalogue et les données transactionnelles sur un même serveur).

### 4.2 Modèle de données PostgreSQL

Un serveur, une base `Market`, **quatre schémas et quatre rôles** :

| Schéma | Rôle SQL | Tables principales |
|---|---|---|
| `orders` | `orders_svc` | `customers`, `orders` (partitionnée par mois), `order_items`, `idempotency_keys`, `outbox`, `saga_compensations` |
| `inventory` | `inventory_svc` | `warehouses` (capacité), `stock` (produit × entrepôt), `reservations`, `outbox` |
| `payments` | `payments_svc` | `payments`, `test_cards` (empreintes seulement) |
| `auth` | `auth_svc` | `users`, `roles`, `user_roles` |

S'y ajoutent `analytics` (résultats de Spark, rôle `dashboard_svc` en lecture), et `batch` (historique des
traitements, rôle `batch_svc`). Les scripts de création sont les migrations rejouables de `db/migrations/`, lancées
par `db/migrate.py`.

**Intégrité** : clés étrangères à l'intérieur d'un schéma, contraintes `CHECK` sur les quantités et les montants
(`reserved <= quantity`, `total_cents >= 0`), prix en centimes. Une commande, ses lignes et sa clé d'idempotence
sont écrites dans **une seule transaction**. La réservation de stock prend ses verrous `FOR UPDATE` dans un ordre
fixe, ce qui évite les interblocages.

### 4.3 Index et partitionnement

Les index suivent les écrans : `(status, created_at DESC)` pour la liste des commandes, `(customer_id)`,
`order_items(product_id)`, et un index partiel des stocks bas. La mesure avant/après avec `EXPLAIN ANALYZE` est
dans `docs/explain-results.txt`. Exemple : une requête de la liste des commandes passe de **44 ms à 0,35 ms**.

`orders.orders` est **partitionnée par mois** sur `created_at`. Une fonction `orders.ensure_partitions()` crée le
mois courant et les trois suivants, et le job de nuit `partition-maintenance` échoue si la partition par défaut
contient des lignes (signe d'une partition oubliée). `EXPLAIN` montre l'élagage : une requête sur un mois ne lit
que sa partition. Conséquence du partitionnement : la clé primaire devient `(id, created_at)`, et l'unicité de la
clé d'idempotence passe dans une table dédiée.

### 4.4 Sauvegarde et restauration testées

`db/backup.py` fait un `pg_dump` et un export du catalogue MongoDB, chaque nuit à 01:30, en gardant les 7 dernières
sauvegardes. `db/backup_restore_test.py` **restaure** dans une base neuve et compare table par table : nombre de
lignes et sommes de contrôle. Résultat : sauvegarde de 12 Mo en 1,7 s, restauration en 2,1 s, **15 tables et le
catalogue identiques** (`docs/backup-restore-report.md`). En production, on ajouterait l'archivage des journaux
WAL pour restaurer à un instant donné.

### 4.5 Le catalogue MongoDB

Un document par produit, avec un champ `attributes` libre et un champ `status` (`active` ou `inactive`).
`product_id` est un entier attribué par un compteur atomique : c'est la clé partagée avec PostgreSQL. Index :
unique sur `product_id`, `(category, status)`, et index texte en français sur `(name, description)`.
Le CRUD est exposé en **GraphQL**. **Un produit déjà commandé n'est jamais supprimé, il est archivé** : le
Catalogue demande au service Commandes si le produit a été commandé, par son API, jamais par sa base.

---

## 5. Volet 2 — Data Lake & Lakehouse

### 5.1 Stockage objet et format de table

Les fichiers sont dans un **stockage objet compatible S3** (SeaweedFS, bucket `lakehouse`), au format **Delta
Lake 4.4**, transformés par **Spark 4.2**. MinIO, cité par le sujet, ne publie plus de binaires (HTTP 410) et ne
s'installe plus sans Docker. Passer à MinIO ou à AWS S3 ne changerait que l'adresse et les clés (ADR-004).

Delta a été préféré à Iceberg pour son intégration à Spark sur ce poste, et à Parquet seul parce qu'une écriture
interrompue laisserait des fichiers à moitié écrits.

### 5.2 Les quatre zones et le passage de l'une à l'autre

| Zone | Contenu | Quand une donnée y entre |
|---|---|---|
| **raw** | Copie brute, en ajout seul, avec `_source`, `_ingested_at` et `_batch_id` | En continu pour Kafka (écriture toutes les 30 s) ; chaque nuit pour PostgreSQL et MongoDB, avec une **même date de coupure** pour toutes les tables |
| **staging** | Typé, dédoublonné, **pseudonymisé** (email → SHA-256 salé, nom supprimé) | Au passage du pipeline, dès qu'une donnée raw est lue |
| **curated** | Données propres ; les lignes en erreur partent en `quarantine/` | Après les contrôles de qualité automatiques |
| **consumption** | Agrégats pour les équipes : ventes par catégorie et par région, remplissage des entrepôts, entonnoir | Calculés à partir de curated |

Le pipeline (`data/lakehouse/pipeline.py`) est lancé chaque nuit par le moteur batch, après la sauvegarde.

### 5.3 Qualité des données

`data/lakehouse/quality.py` applique des règles déclarées par jeu de données : pas de valeur vide, pas de doublon
sur la clé, des valeurs normales (quantité positive, réservé inférieur ou égal au stock, capacité positive…). Les
lignes rejetées vont en **quarantaine**, avec la liste des règles violées. Le rapport est écrit dans
`docs/quality-report.json`. Au premier passage, ces règles ont trouvé un vrai défaut (section 11).

`data/lakehouse/quality_demo.py` permet de montrer la quarantaine au jury : il ajoute trois lignes fausses
(quantité négative, réservé supérieur au stock, capacité nulle) et montre qu'elles sont toutes écartées.

### 5.4 Catalogue de données et traçabilité

`data/lakehouse/catalog.yaml` décrit chaque jeu de données : source, responsable, description. Le pipeline le
complète automatiquement (version Delta, nombre de lignes, colonnes, date) dans `_catalog/catalog.json` et dans
`docs/data-catalog.md`, soit **25 jeux de données**. Chaque ligne raw porte son lot d'origine (`_batch_id`).

### 5.5 Historique et time-travel

Delta garde chaque version d'une table. `data/lakehouse/time_travel.py` le démontre : il écrit un lot erroné
(par exemple un taux de remplissage à 999 %), lit la version précédente avec `versionAsOf`, puis revient en arrière
avec `RESTORE`. Le retour est garanti même en cas d'erreur pendant la démonstration. Limite : les versions
au-delà de la rétention (7 jours) ne sont plus lisibles, et le script prend donc la plus ancienne version lisible.

### 5.6 Ingestion batch et streaming

- **Streaming** : le job Spark écrit les trois topics Kafka dans la zone raw.
- **Batch** : le pipeline lit PostgreSQL avec le rôle `lake_reader` (lecture seule, sans accès au schéma `auth`), et
  MongoDB. C'est une exception assumée à la règle « un service ne lit jamais les données d'un autre » : ce n'est pas
  un service, mais la plateforme data qui extrait, comme le ferait un réplica analytique (ADR-004).
- **Orchestration** : un ordonnanceur maison à file unique (ADR-009) enchaîne sauvegarde → pipeline, vérifie
  qu'il reste 1,8 Go de mémoire libre, et met le streaming en pause pendant Spark.

---

## 6. Volet 3 — Plateforme scalable & API

### 6.1 Découpage en microservices

| Service | Rôle | Données | Appelle |
|---|---|---|---|
| Commandes (8001) | Crée et lit les commandes, orchestre la Saga | PostgreSQL `orders` | Catalogue, Stock, Paiement |
| Stock (8002) | Quantités, entrepôts, réservations | PostgreSQL `inventory` | Catalogue (vérification d'un produit) |
| Paiement (8003) | Encaisse, rembourse | PostgreSQL `payments` | — |
| Catalogue (8004) | Produits (GraphQL), photos, suivi des clics | MongoDB, S3 | Stock, Commandes |
| Auth (8005) | Connexion, JWT, rôles | PostgreSQL `auth` | — |
| Dashboard (8006) | Indicateurs, alertes, santé | `analytics` (lecture) | Stock, Catalogue, Prometheus |
| Recommandations (8007, bonus) | « Achetés ensemble » | Neo4j | Commandes |
| Moteur batch (8008) | Traitements par lots | PostgreSQL `batch` | scripts des jobs |

Tous partagent une bibliothèque commune (`libs/market_common`) : configuration, sécurité JWT/RBAC, format d'erreur,
logs JSON, métriques, traces, client HTTP résilient et outbox.

### 6.2 Contrats d'API

Les contrats sont écrits d'abord et versionnés avec le code : 9 contrats OpenAPI (`contracts/openapi/*.v1.yaml`),
un schéma GraphQL (`contracts/graphql/catalog.graphql`) et trois schémas JSON pour les événements Kafka. Toutes les
routes commencent par `/v1/`. Chaque contrat déclare sa sécurité (`securitySchemes`), et les routes publiques le
disent explicitement (`security: []`). Un test unitaire vérifie ces règles sur tous les contrats, et un test de bout
en bout valide les vraies réponses de l'API Dashboard contre son contrat.

### 6.3 API gateway, authentification et rôles

**NGINX** sur le port 8090 est la seule porte d'entrée (ADR-005). Chaque appel `/api/v1/*` est d'abord vérifié
par une sous-requête vers `GET /v1/auth/verify` : jeton absent, mal signé ou expiré, et c'est 401. La gateway
limite aussi les appels : 30 par seconde et par adresse IP, et 10 par minute sur la connexion.

**Chaque service vérifie ensuite le rôle** avec une dépendance réutilisable, `require_roles("analyst", "admin")`, et
le Catalogue contrôle chaque requête et chaque mutation GraphQL. Rôle insuffisant : 403. Chaque refus est écrit dans
les logs, avec l'utilisateur et l'action.

- **JWT HS256 de 15 minutes**, avec `sub`, `roles` et `exp`, sans email ; jeton de renouvellement de 8 heures.
- Mots de passe hachés avec **bcrypt**.
- **Comptes techniques** : une clé d'API hachée, échangée contre un JWT court du rôle `service_account`. Le jeton
  porte aussi le nom du service : seul `orders-svc` peut réserver du stock ou créer un paiement.
- **Six rôles** : les cinq du sujet, plus `customer` pour les clients de la boutique. La matrice des droits est en
  annexe C.

### 6.4 Résilience

Le client HTTP commun (`market_common/resilience.py`) applique à chaque appel entre services :

- un **timeout** de 2 s ;
- un **retry** avec attente croissante, seulement pour les appels idempotents ;
- un **circuit breaker** : ouvert après 3 échecs, pendant 15 s, puis un appel d'essai ;
- un **bulkhead** : 10 appels simultanés au plus vers un même service.

Démonstration (`scripts/demo_circuit_breaker.py`) : Paiement arrêté, la première commande échoue en 7 s (timeout
et retry), les suivantes en **70 ms** car le circuit est ouvert. Le stock est rendu à chaque fois.

### 6.5 Cohérence : Saga, idempotence et outbox

- **Saga orchestrée** par le service Commandes, avec compensation si le paiement échoue (ADR-006). Une compensation
  qui échoue elle-même est enregistrée et rejouée par un job toutes les 10 s.
- **Idempotence** : la même `Idempotency-Key` renvoie la même commande et ne réserve qu'une fois. La clé du
  paiement en est dérivée : un client n'est jamais débité deux fois.
- **Issue incertaine** : si la réponse du paiement se perd, la commande reste en attente avec son stock réservé, et
  un job relit le paiement par sa clé avant de trancher.
- **Outbox transactionnel** (ADR-010) : chaque événement Kafka est écrit dans la même transaction que la donnée, puis
  publié par un relais qui attend l'accusé de Kafka. Démonstration : Kafka arrêté, trois commandes passent
  normalement, et leurs événements sont publiés dans l'ordre au retour de Kafka.

### 6.6 Observabilité

- **Prometheus** relève toutes les 5 s les métriques des 8 services (requêtes, temps de réponse, circuit breakers),
  de la gateway et du job Spark (débit, lag, durée des batchs).
- **Règles** : un service est **dégradé** s'il est arrêté, si son p95 dépasse 500 ms ou si ses erreurs dépassent 1 %.
  L'alerte `ServiceDegraded` se déclenche après 15 s, avec des alertes détaillées (`ServiceDown`, `KafkaLagHigh`,
  `OutboxBacklog`, `BatchJobFailed`…).
- **Grafana** : statut OK ou dégradé par service, alertes actives, p95, erreurs, débit, circuit breakers, gateway,
  lag et débit Kafka.
- **Traces OpenTelemetry**, consultées dans **Jaeger** (ADR-013) : requêtes reçues, appels entre services, requêtes
  SQL (texte seul, jamais les valeurs) et commandes MongoDB. L'identifiant tiré par la gateway devient celui de la
  trace : le même `trace_id` se retrouve dans le log NGINX, les logs JSON, le message d'erreur et Jaeger.
- **Logs JSON**, un fichier par service, archivés 14 jours.

### 6.7 Déploiement

Tout démarre avec **une commande** : `powershell -ExecutionPolicy Bypass -File start-all.ps1`. Le choix de ne pas
utiliser Docker est justifié dans ADR-014 : contraintes du poste et mémoire. Chaque service est déjà prêt pour un
conteneur (configuration par variables d'environnement, sonde `/health`, aucune donnée sur son disque).

---

## 7. Volet 4 — Traitement temps réel

### 7.1 Le pipeline de streaming

**Kafka 4.4** (mode KRaft, sans ZooKeeper) et **Spark 4.2 Structured Streaming**, en micro-batchs de 5 s (ADR-003).
Flink a été écarté : un second moteur à maîtriser, alors que Spark sert aussi au batch du lake.

| Topic | Clé | Partitions | Producteur |
|---|---|---|---|
| `order-events` | `order_id` | 3 | outbox du service Commandes |
| `clickstream-events` | `session_id` | 6 | boutique (via le Catalogue) et simulateur |
| `stock-events` | `warehouse_id` | 3 | outbox du service Stock : un entrepôt = une partition, ordre garanti |

### 7.2 Fenêtres, état et watermark

- fenêtres fixes d'une minute pour les chiffres du jour ;
- **watermark** de 2 min : le retard maximum accepté pour un événement ;
- fenêtres de **session** pour les paniers abandonnés (2 min en démonstration, 30 min en production) ;
- fenêtres glissantes de 5 min pour la fraude par « test de cartes » ;
- **état** par produit et par entrepôt pour le stock, avec dédoublonnage par `event_id`.

### 7.3 Tolérance aux pannes et exactly-once

L'exactly-once repose sur trois éléments :

1. le **checkpoint** enregistre les positions Kafka et l'état des fenêtres avant de valider un micro-batch ;
2. après une panne, Spark rejoue le micro-batch non validé ;
3. les écritures sont **idempotentes** : on écrit la valeur complète d'une fenêtre, pas un incrément ; chaque alerte
   a un identifiant déterministe ; et l'écriture Delta est transactionnelle.

Vérifié : job tué pendant un trafic continu puis relancé, **175 événements dans Kafka, 175 comptés par Spark**,
sans perte ni doublon. La démonstration `scripts/demo_spark_recovery.py` montre en plus que la boutique continue de
vendre pendant la panne, et que les alertes manquées apparaissent à la reprise.

### 7.4 Cas d'usage temps réel

Sept types d'alertes, affichées en direct dans la Vue d'ensemble :

| Alerte | Règle |
|---|---|
| Stock bas / rupture proche | Disponible sous le seuil du produit dans un entrepôt |
| Saturation d'entrepôt | Remplissage au-dessus de 90 %, une alerte par entrepôt et par heure |
| Paiement refusé | Chaque refus |
| Fraude suspectée | Carte signalée volée, ou 3 refus en 5 min pour un même client (ADR-012) |
| Échecs de paiement en série | 5 refus ou plus par minute, tous clients confondus (signe d'une panne du prestataire) |
| Pic de commandes | 40 commandes ou plus dans une fenêtre d'une minute (seuil réglable) |
| Panier abandonné | Session close avec un panier non vide et sans achat (ADR-011) |

Les clics de la **vraie boutique** sont suivis (`POST /v1/events/clicks`, sans donnée personnelle) : un panier
rempli à la main est détecté comme abandonné.

### 7.5 Surveillance du flux

Le job Spark expose ses métriques sur le port 8010 : messages par seconde par topic, lag de lecture, durée et
fraîcheur des micro-batchs. Elles sont dans Grafana, avec l'alerte `KafkaLagHigh` au-delà de 1 000 messages et
`StreamingStale` si des messages attendent sans batch depuis 2 min.

### 7.6 Le temps réel, rôle par rôle

Le sujet demande où le streaming est vraiment utile. Notre arbitrage (ADR-007) :

| Rôle | Adéquation | Ce que nous avons fait |
|---|---|---|
| service_account (paiement, fraude) | Très forte | Alertes de fraude en quelques secondes |
| logistics | Forte | Topic partitionné par entrepôt, alerte de saturation |
| admin | Forte | Santé toutes les 5 s, lag Kafka |
| analyst | Moyenne | Fenêtres d'une minute pré-agrégées, analyses de fond en batch |
| catalog_manager | Faible | **Pas de streaming** : une API suffit, l'effet est immédiat |

---

## 8. Les cinq onglets et l'origine de leurs données

| Onglet | Ce que l'écran montre | D'où viennent les données |
|---|---|---|
| Vue d'ensemble | Commandes, chiffre d'affaires, panier moyen, taux de rupture ; graphique heure par heure ; produits bientôt en rupture ; alertes en direct | Kafka → Spark → `analytics` ; stock lu par l'API Stock ; noms par le Catalogue |
| Commandes | Liste des commandes, client, montant, statut | API REST du service Commandes (PostgreSQL) |
| Catalogue | Fiches produits, caractéristiques variables, stock ; formulaire de création et de modification | API GraphQL du Catalogue (MongoDB), stock par l'API Stock |
| Logistique | Entrepôts, taux de remplissage, statut normal ou saturation proche | Kafka `stock-events` → Spark → `analytics.stock_state` (la zone consumption du lake en garde le calcul quotidien, `warehouse_fill`) |
| Observabilité | Statut de chaque service, indicateurs, traitements par lots | Sondes `/health`, Prometheus, moteur batch ; lien vers Grafana |

---

## 9. Sécurité et données personnelles (RGPD)

- **Aucun secret dans le dépôt** : tout est dans `.env`, exclu par `.gitignore`. Les 19 secrets ont été cherchés dans
  les fichiers du projet : aucun n'y figure. L'intégration continue vérifie qu'aucun `.env` n'est versionné.
- **Minimisation** : le JWT ne contient pas d'email ; les traces ne contiennent pas les valeurs SQL ; Neo4j ne contient
  aucun client ; le suivi des clics n'a ni jeton ni identifiant client.
- **Pseudonymisation dès la zone staging** : l'email devient un SHA-256 salé, le nom n'est pas conservé.
- **Cartes bancaires** (PCI DSS) : seule l'empreinte et les 4 derniers chiffres sont gardés ; le numéro n'est jamais
  écrit, ni journalisé, ni envoyé dans Kafka.
- **Moindre privilège** : un rôle SQL par service, limité à son schéma ; les comptes techniques n'ont que les routes
  dont ils ont besoin.
- **Conservation limitée** : logs archivés 14 jours, outbox purgée après 72 h.

---

## 10. Tests, qualité et intégration continue

| Niveau | Nombre | Ce qui est vérifié | Où ça tourne |
|---|---|---|---|
| Unitaires | 56 | JWT et rôles (401 absent, expiré, mal signé ; 403), circuit breaker, cartes, moteur batch, contrats | À chaque push, dans GitHub Actions |
| Intégration | 9 | Reprise de la Saga, partitions, sur une base PostgreSQL jetable | Sur le poste |
| Bout en bout | 115 | Parcours complets par la gateway : commandes, Saga, droits, outbox, catalogue, recommandations, contrat du tableau de bord | Sur le poste, plateforme lancée |

Les tests de bout en bout ne contiennent aucune donnée en dur : ils lisent produits, prix, stocks et clients par les
API avant chaque scénario. La qualité des données est contrôlée à chaque passage du pipeline (section 5.3), et un
contrôle de cohérence de nuit compare commandes, paiements et stock.

---

## 11. Difficultés rencontrées et arbitrages

*Cette section rassemble les problèmes réels rencontrés pendant le projet. L'équipe la complète avec son propre
retour d'expérience.*

**Lignes orphelines dans le lake.** Au premier passage, les règles de qualité ont rejeté 10 lignes de commande sans
commande. Cause : les tables étaient extraites l'une après l'autre pendant que des commandes arrivaient. Correction :
une même date de coupure pour toutes les tables. La qualité automatique a donc trouvé un vrai défaut.

**Un client débité pour une commande en échec (commande 402010).** Sous forte charge, l'appel au Paiement a été
abandonné après 2 s ; la Saga a rendu le stock et annulé la commande, mais le Paiement, saturé, a enregistré le
paiement 0,4 s plus tard. Corrections : une échéance sur chaque demande de paiement (au-delà, refus sans écriture),
un job qui tranche les paiements incertains, et une route de remboursement. Le client a été remboursé. Arbitrage :
rembourser plutôt que livrer une commande que le client croyait annulée.

**Stock bloqué après une compensation ratée.** Sous charge, une compensation de la Saga échouait aussi, et du stock
restait réservé pour des commandes annulées. Correction : les compensations non confirmées sont enregistrées en base
et rejouées par un job ; démontré avec `scripts/demo_reconciliation.py`.

**« Et si Kafka tombe ? »** Les événements étaient publiés juste après le commit, et perdus si Kafka était arrêté.
Arbitrage : outbox transactionnel plutôt que Debezium, trop lourd pour le poste (ADR-010).

**La mémoire du poste.** Deux applications Spark ne tiennent pas ensemble. Le moteur batch vérifie la mémoire
libre et met le streaming en pause ; il a déjà refusé de lancer le pipeline faute de mémoire, ce qui est le
comportement voulu. Arbitrage : un ordonnanceur maison plutôt qu'Airflow, qui ne tourne pas nativement sous Windows.

**MinIO indisponible.** MinIO ne publie plus de binaires. Arbitrage : SeaweedFS, compatible S3, sans changement de
code (ADR-004).

**Traces en double.** La première version des traces ajoutait une instrumentation de FastAPI alors que FastAPI 0.163
trace déjà les requêtes lui-même : chaque requête apparaissait deux fois. Correction : s'appuyer sur le traçage
natif. Le connecteur Jaeger de Grafana n'est pas compatible avec Jaeger 2.23 : les traces se consultent donc dans
l'interface de Jaeger.

**Time-travel et rétention.** La démonstration lisait la version 0 d'une table, effacée après 7 jours de
rétention. Correction : lire la plus ancienne version encore disponible, et garantir le retour à la bonne version
même si la démonstration est interrompue.

**Alerte de fraude trompeuse.** « 5 refus par minute, tous clients » signalait une panne du prestataire, pas un
fraudeur. Arbitrage : une règle par client (3 refus en 5 min) et la carte volée, l'ancienne règle étant renommée
en alerte d'exploitation (ADR-012).

---

## 12. Écarts avec le sujet, simplifications assumées

| Attendu du sujet | Ce que nous avons fait | Justification |
|---|---|---|
| Services lancés avec docker-compose | Exécutables natifs et scripts PowerShell, une seule commande | Contraintes du poste et mémoire ; services prêts pour un conteneur ; plan B décrit (ADR-014) |
| MinIO ou S3 | SeaweedFS, compatible S3 | MinIO ne publie plus de binaires (ADR-004) |
| Tests lancés à chaque commit | Tests unitaires et contrats dans GitHub Actions ; intégration et bout en bout sur le poste | Ces derniers demandent PostgreSQL ou toute la plateforme |
| Paiement « refuse au-dessus de 200 € » | Cartes de test qui décident du résultat | Plus réaliste : une banque refuse une carte, pas un montant (ADR-012) |
| 5 rôles | 6 rôles (`customer` en plus) | Les clients de la boutique doivent commander sans rôle interne (ADR-005) |

---

## 13. Limites connues et suites

- **Traces** : elles s'arrêtent à Kafka ; il faudrait transporter le contexte dans les en-têtes des événements jusqu'à
  Spark. Jaeger garde les traces en mémoire.
- **Alertes** : affichées dans Grafana et l'interface, sans notification (Alertmanager vers un e-mail ou un canal).
- **Sécurité** : JWT HS256, donc un secret partagé ; RS256 en production. Pas de révocation immédiate d'un jeton.
- **Une instance par service** : la file du moteur batch et le relais outbox supposent une seule instance ; à plusieurs,
  un verrou PostgreSQL serait nécessaire.
- **Consentement** pour le suivi des clics : non géré dans ce prototype.
- **Passage à l'échelle** : plus de partitions Kafka et un cluster Spark si le lag grimpe ; réplicas PostgreSQL en
  lecture ; capture des changements (Debezium) pour ne plus lire la base de production dans le lake.

---

## 14. Guide d'utilisation

**Installation** (une fois) : voir le README, section « Prérequis » (PostgreSQL 18, MongoDB, Python 3.14, Node,
Java 17, Kafka, NGINX, SeaweedFS, Prometheus, Grafana, Jaeger, Neo4j). Copier `.env.example` en `.env` et le remplir.

**Démarrer et arrêter** :
```powershell
powershell -ExecutionPolicy Bypass -File start-all.ps1     # -NoStreaming : sans Spark ; -NoBatch : jobs à la main
powershell -ExecutionPolicy Bypass -File stop-all.ps1
```

**Adresses** : interface http://localhost:4200 ; gateway http://localhost:8090/api/v1 ; Grafana
http://127.0.0.1:3000 ; Jaeger http://127.0.0.1:16686 ; Swagger de chaque service sur http://127.0.0.1:800x/docs.

**Comptes de démonstration** : `admin@`, `catalogue@`, `analyste@` et `logistique@madeintunisia.tn`, avec le mot de
passe `DEMO_PASSWORD` du `.env`.

**Démonstrations** :

| Démonstration | Commande |
|---|---|
| Circuit breaker qui s'ouvre | `.venv\Scripts\python scripts\demo_circuit_breaker.py` |
| Kafka arrêté, aucun événement perdu | `.venv\Scripts\python scripts\demo_outbox.py` |
| Panne de Spark, reprise sans perte | `.venv\Scripts\python scripts\demo_spark_recovery.py` |
| Service arrêté → « dégradé » dans Grafana | arrêter un service (ex. Paiement, port 8003), puis `scripts\start-services.ps1` |
| 401, 401 expiré, 403, 200 sur le même appel | `.venv\Scripts\python scripts\demo_jeton_expire.py` |
| Time-travel Delta | `.venv\Scripts\python data\lakehouse\time_travel.py` |
| Quarantaine des données fausses | `.venv\Scripts\python data\lakehouse\quality_demo.py` |
| EXPLAIN avant / après | `powershell -File scripts\demo-explain.ps1` |
| Sauvegarde et restauration | `.venv\Scripts\python db\backup_restore_test.py` |

---

## Annexe A — Index des ADR

| ADR | Décision | Volet(s) |
|---|---|---|
| 001 | PostgreSQL pour les commandes et le stock | 1 |
| 002 | MongoDB pour le catalogue | 1, 3 |
| 003 | Kafka + Spark Structured Streaming, exactly-once | 4 |
| 004 | Lakehouse Delta sur S3 (SeaweedFS), 4 zones | 2 |
| 005 | Gateway NGINX, JWT et RBAC | 3 |
| 006 | Saga orchestrée, idempotence, résilience | 3 |
| 007 | Temps réel : arbitrage par rôle | 4, 2 |
| 008 | Recommandations Neo4j (bonus) | 1, 4 |
| 009 | Moteur batch à file unique | 2, 3 |
| 010 | Outbox transactionnel | 3, 4 |
| 011 | Suivi de navigation de la boutique | 3, 4 |
| 012 | Cartes de test et règles de fraude | 3, 4 |
| 013 | Traces OpenTelemetry et Jaeger | 3 |
| 014 | Déploiement local sans Docker | 3 |

Chaque fiche tient sur une page : contexte, options, décision avec l'arbitrage CAP/BASE, conséquences et plan B. Les
versions détaillées sont dans `docs/adr/details/`.

## Annexe B — Index des contrats d'API

| Contrat | Service | Type |
|---|---|---|
| `contracts/openapi/auth.v1.yaml` | Auth | REST |
| `contracts/openapi/orders.v1.yaml` | Commandes | REST |
| `contracts/openapi/stock.v1.yaml` | Stock | REST |
| `contracts/openapi/payment.v1.yaml` | Paiement | REST |
| `contracts/graphql/catalog.graphql` | Catalogue | GraphQL |
| `contracts/openapi/catalog-media.v1.yaml` | Catalogue (photos) | REST |
| `contracts/openapi/clickstream.v1.yaml` | Catalogue (clics) | REST |
| `contracts/openapi/dashboard.v1.yaml` | Dashboard | REST |
| `contracts/openapi/recommendations.v1.yaml` | Recommandations | REST |
| `contracts/openapi/batch.v1.yaml` | Moteur batch | REST |
| `contracts/events/*.json` | Événements Kafka | JSON Schema |

## Annexe C — Matrice des droits

L = lire, E = écrire, — = interdit (403).

| Action (API) | admin | catalog_manager | analyst | logistics | service_account |
|---|---|---|---|---|---|
| `GET /v1/orders` | L | — | L | L | L |
| `POST /v1/orders` | E | — | — | — | E |
| GraphQL : lire le catalogue | L | L | L | L | L |
| GraphQL : mutation produit | E | E | — | — | — |
| `GET /v1/warehouses` | L | — | L | L | — |
| `PUT /v1/inventory/{id}` | E | — | — | E | E |
| `GET /v1/dashboard/summary` | L | L | L | L | — |
| `POST /v1/admin/users`, `POST /v1/admin/roles` | E | — | — | — | — |

Le rôle `customer` peut en plus lire le catalogue, créer une commande pour lui-même et lire uniquement ses propres
commandes.

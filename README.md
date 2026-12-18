# Qallaline — plateforme data e-commerce

Projet final du Mastère Data & Generative AI Engineering (Efrei). Plateforme data de bout en bout pour
**Qallaline**, une maison d'artisanat tunisien en ligne (poterie de Nabeul, kilims de Kairouan,
maroquinerie, bois d'olivier de Sfax, bijoux de Djerba), avec 3 entrepôts : Tunis, Sfax, Nabeul.

Tout tourne **en local sous Windows, sans Docker** (choix justifié dans ADR-014). Backend Python (FastAPI), interface Angular.
Dossier technique : [`docs/dossier-technique.md`](docs/dossier-technique.md).

## Architecture

```
 Interface Angular (5 onglets) ──► API gateway NGINX :8090  (JWT vérifié, limitation de débit)
                                        │
        ┌──────────────┬────────────────┼───────────────┬──────────────┬───────────────┐
   auth :8005    orders :8001     inventory :8002   payment :8003   catalog :8004   dashboard :8006
   (JWT, RBAC)   (Saga, REST)     (stock, REST)     (REST)          (GraphQL)       (indicateurs)
        │              │                 │               │               │               │
   PostgreSQL 18 « Market » : un schéma + un rôle par service            MongoDB      schéma analytics
   (auth, orders partitionné/mois, inventory, payments)                   catalog      (résultats Spark)
                       │                 │                                                ▲
                       └── événements ───┴──► Kafka 4.4 (order / clickstream / stock-events)
                                                    │
                                     Spark Structured Streaming (fenêtres, watermark, checkpoint)
                                       ├──► alertes + agrégats ──► analytics ──────────────┘
                                       └──► Data Lake (raw) ── pipeline batch ──► staging ► curated ► consumption
                                              Delta Lake sur stockage objet S3 (SeaweedFS :9000)
```

| Volet | Ce qui est livré | Où |
|---|---|---|
| 1. Stockage | Schéma par service, rôles isolés, FK + CHECK, transactions, partitionnement mensuel, index mesurés (EXPLAIN), sauvegarde **restaurée et vérifiée** | `db/`, `docs/explain-results.txt`, `docs/backup-restore-report.md` |
| 2. Lakehouse | 4 zones Delta sur S3, ingestion batch (PostgreSQL, MongoDB) et streaming (Kafka), qualité + quarantaine, pseudonymisation, catalogue, time travel | `data/lakehouse/`, `docs/data-catalog.md`, `docs/quality-report.json` |
| 3. Plateforme & API | 8 services FastAPI, REST **et** GraphQL contract-first versionnés `/v1`, gateway, JWT/RBAC, Saga, **outbox transactionnel**, idempotence, timeout/retry/circuit breaker/bulkhead, logs JSON, métriques | `contracts/`, `services/`, `gateway/`, `libs/market_common/` |
| 4. Temps réel | Kafka + Spark Streaming : fenêtres 1 min, watermark, session, dédoublonnage, checkpoint, exactly-once, 7 types d'alertes, métriques du flux (lag). Clics de la **vraie boutique** suivis (`POST /v1/events/clicks`, sans donnée personnelle) en plus du simulateur | `data/streaming/`, `data/producer/`, `contracts/openapi/clickstream.v1.yaml`, ADR-011 |
| Moteur batch | Ordonnanceur de jobs déclarés dans un fichier : partitions (01:00), contrôle de cohérence commandes / paiements / stock (01:15), sauvegarde (01:30), pipeline Lakehouse Spark enchaîné après la sauvegarde, rechargement du graphe (03:30). File unique, rattrapage au démarrage, nouveaux essais, pause du streaming pendant Spark, historique en base, alertes, panneau dans l'onglet Observabilité | `services/batch-engine/`, `platform/batch/jobs.yaml`, `contracts/openapi/batch.v1.yaml`, ADR-009 |
| Bonus. Recommandations | « Les clients qui ont acheté ceci ont aussi acheté… » : graphe **Neo4j** chargé par l'API du service Commandes puis tenu à jour par Kafka (~1 s), score cosinus pondéré par l'ancienneté, aucune donnée client dans le graphe | `services/recommendation-service/`, `contracts/openapi/recommendations.v1.yaml`, ADR-008 |

Les choix sont argumentés dans **`docs/adr/`** (ADR-001 à ADR-015), une fiche d'une page par décision : contexte, options,
décision (CAP/BASE), conséquences et plan B. Les versions détaillées (mesures, incidents) sont dans `docs/adr/details/`.

## Prérequis (installés une fois)

| Outil | Version | Remarque |
|---|---|---|
| PostgreSQL | 18 | base `Market`, service Windows |
| MongoDB Community | 9.0 | service Windows |
| Python | 3.14 | `py -3.14 -m venv .venv` |
| Node.js / Angular CLI | 26 / 22 | `npm i -g @angular/cli`, puis `npm install` dans `ui/` |
| Java (Temurin) | 17 | Kafka et Spark |
| Kafka | 4.4.0 | `%USERPROFILE%\mit-tools\kafka` (les scripts .bat ne supportent pas les espaces du chemin du projet) |
| winutils + hadoop.dll | Hadoop 3.3.6 | `%USERPROFILE%\mit-tools\hadoop\bin` (Spark sous Windows) |
| NGINX | 1.30 | `tools\nginx` |
| SeaweedFS | 4.53 | `tools\seaweedfs\weed.exe` (MinIO ne publie plus de binaires, voir ADR-004) |
| Prometheus | 3.16 | `%USERPROFILE%\mit-tools\prometheus` (binaire Windows officiel) |
| Grafana OSS | 13.3 | `%USERPROFILE%\mit-tools\grafana` (zip Windows officiel) |
| Neo4j Community | 5.26 LTS | `%USERPROFILE%\mit-tools\neo4j` (zip Windows officiel, neo4j.com ; dernière version compatible Java 17). Pilote Python : `.venv\Scripts\pip install neo4j` |

```powershell
py -3.14 -m venv .venv
.venv\Scripts\pip install -e libs\market_common
.venv\Scripts\pip install fastapi "uvicorn[standard]" sqlalchemy "psycopg[binary]" pyjwt bcrypt httpx strawberry-graphql pymongo prometheus-client python-dotenv delta-spark confluent-kafka boto3 pyyaml pytest jsonschema markdown pypdf
copy .env.example .env          # puis remplir les valeurs (mots de passe, clés, sel)
.venv\Scripts\python db\migrate.py   # base Market vide créée au préalable : 000 crée schémas et tables de référence,
                                     # puis 001 → 015 ; structure + référentiels (rôles RBAC, 3 entrepôts), aucune donnée métier
.venv\Scripts\python db\create_service_account.py BATCH_SVC_API_KEY   # compte technique du moteur batch
.venv\Scripts\python db\create_service_account.py RECO_SVC_API_KEY    # compte technique des recommandations
cd ui; npm install; cd ..
```

### Où sont les données

Les données vivent **uniquement dans les bases** : PostgreSQL `Market` (clients, commandes, stock,
paiements, comptes et rôles) et MongoDB `market.catalog` (produits). Le code n'en contient aucune :
le simulateur, l'interface et les tests lisent clients, produits, prix, stocks et entrepôts via les API.

- Produits : saisis par l'équipe catalogue (onglet Catalogue ou mutation GraphQL `createProduct`),
  ce qui crée aussi la ligne de stock dans l'entrepôt choisi.
- Utilisateurs internes : créés par un administrateur (`POST /v1/admin/users`).
- Clients : comptes créés par l'inscription (`POST /v1/auth/register`, rôle `customer` imposé), puis fiche
  client (`PUT /v1/customers/me`) à la première commande.
- Photos produits : vraies photos sous licence libre (Wikimedia Commons, CC0 / CC BY / CC BY-SA / domaine
  public), choisies une par une (`db/product_photos.json`). `db/import_product_photos.py` les dépose dans le
  stockage objet (`s3://catalog-media/products/<id>.jpg`) et renseigne `image_url` et `image_credit` dans
  MongoDB. Le catalogue les sert sur `GET /v1/media/products/<id>.jpg`, une route publique de la gateway comme
  la lecture du catalogue. Le crédit (auteur, licence, source) exigé par les licences est sur la page
  « Crédits photos » (lien en pied de page). Les produits sans photo affichent « Photo à venir ».
- Boutique : fiche produit `/catalog/<id>` (grande photo, caractéristiques, stock disponible via l'API Stock),
  panier `/panier` gardé dans le navigateur (localStorage, partagé entre onglets, conservé à la connexion),
  commande et fiche de livraison à la première commande, puis « Mes commandes ».
- Prix en euros : `db/catalog_to_eur.py` (taux fixe 3,40 TND/€, sauvegarde préalable du catalogue).
- Nouveau poste : restaurer la dernière sauvegarde (`pg_restore` du fichier `backups\market-*.dump`,
  import du `backups\catalog-*.json` dans MongoDB) — voir `db/backup_restore_test.py`.

## Démarrer — une seule commande

```powershell
powershell -ExecutionPolicy Bypass -File start-all.ps1       # -NoStreaming pour économiser la RAM ; -NoBatch : jobs lancés à la main seulement
powershell -ExecutionPolicy Bypass -File stop-all.ps1
```

| Adresse | Quoi |
|---|---|
| http://localhost:4200 | Interface (5 onglets) |
| http://localhost:8090/api/v1/… | API gateway (seule porte d'entrée) |
| http://127.0.0.1:8001/docs … 8008/docs | Swagger de chaque service (8007 : recommandations, 8008 : moteur batch) |
| http://127.0.0.1:7474 | Neo4j Browser (compte `neo4j`, mot de passe `NEO4J_PASSWORD` du `.env`) |
| http://127.0.0.1:8004/v1/graphql | GraphiQL (catalogue) |
| http://127.0.0.1:8010/metrics | Métriques du flux Spark (débit, lag, durée des batchs) |
| http://127.0.0.1:3000/d/qallaline-plateforme | Tableau de bord Grafana (consultation sans compte ; admin : `GRAFANA_ADMIN_PASSWORD` du `.env`) |
| http://127.0.0.1:9090/alerts | Prometheus : alertes, cibles (`/targets`) |
| http://127.0.0.1:16686 | Jaeger : traces OpenTelemetry (chercher un `trace_id` lu dans un log ou une erreur) |

Comptes de démonstration : `admin@`, `catalogue@`, `analyste@`, `logistique@madeintunisia.tn`,
mot de passe = `DEMO_PASSWORD` du fichier `.env`. L'équipe interne doit se connecter (sinon 401) ; un visiteur
consulte le catalogue sans compte et crée un compte client (« Créer un compte ») au moment de commander.
Rôles et droits : `docs/adr/ADR-005-gateway-nginx-jwt-rbac.md`.

## Observabilité

- **Prometheus** (`platform/prometheus/prometheus.yml`) collecte **toutes les 5 s** les 8 API (`/metrics` : requêtes,
  histogramme des temps de réponse, circuit breakers), la gateway NGINX (sonde `/health` + `stub_status`, publiées par
  l'API du tableau de bord) et le job Spark (débit, durée des batchs, lag Kafka).
- **Règles** (`platform/prometheus/alerts.yml`) : par service, p95, taux d'erreurs, débit et statut **OK / dégradé**
  (`service:healthy`). Dégradé = arrêté, p95 ≥ 500 ms ou erreurs ≥ 1 % (jugés à partir de 5 requêtes/min) ; pipeline
  Kafka dégradé si lag ≥ 1000 ou messages en attente sans batch depuis 2 min. L'alerte **ServiceDegraded** se déclenche
  alors, avec des alertes détaillées (ServiceDown, ServiceSlow, ServiceErrors, CircuitBreakerOpen, GatewayDown,
  KafkaLagHigh, StreamingStale, OutboxBacklog…).
- **Grafana** (`platform/grafana/`, source de données et tableau de bord provisionnés par fichier) : statut par service,
  alertes actives, p95, erreurs, débit, circuit breakers, gateway, lag et débit du pipeline. Bouton « Ouvrir Grafana »
  dans l'onglet Observabilité, qui applique les mêmes règles.
- **Moteur batch** : chaque job expose son dernier statut et l'heure de son dernier succès ; alertes **BatchJobFailed**
  (dernière exécution en échec) et **BatchJobLate** (aucun succès depuis 26 h). L'onglet Observabilité liste les jobs,
  leur prochaine exécution et l'historique ; l'admin peut lancer un job et lire son journal.
- **Vue d'ensemble** : encadré « Observabilité plateforme » (`GET /v1/platform/kpis`, lu dans Prometheus) : latence p95
  et taux d'erreur de toutes les API sur 5 min, débit Kafka par topic sur 1 min (compteur `stream_input_rows_total`
  du job Spark) et lag, colorés selon les mêmes objectifs que les alertes.
- **Traces OpenTelemetry** (ADR-013) : chaque requête est tracée (traçage natif de FastAPI), avec ses appels aux autres
  services (en-tête W3C `traceparent`), ses requêtes SQL et ses commandes MongoDB, exportées vers **Jaeger**
  (http://127.0.0.1:16686). L'identifiant de trace est celui de la
  gateway (`$request_id`) : un même `trace_id` relie le log NGINX, les logs JSON, le corps des erreurs et Jaeger.
- Lancement seul : `powershell -ExecutionPolicy Bypass -File scripts\start-monitoring.ps1` (Prometheus, Grafana,
  Jaeger ; données dans `mit-tools`).
- Démonstration : arrêter un service (ex. Paiement) → statut « Dégradé » et alerte en ~20 s ; le relancer → OK.

## Démonstrations pour le jury

| Ce qu'on montre | Commande |
|---|---|
| Trafic en direct (clics, paniers, commandes réelles via l'API) | `.venv\Scripts\python data\producer\simulator.py --rate 2` |
| **Panier abandonné à la main** (clics de la boutique → Kafka → Spark) | sans compte interne : ajouter des produits au panier sur http://localhost:4200, ne plus y toucher ; après 2 min, naviguer dans une fenêtre privée (ou lancer le simulateur) pour faire avancer le watermark → alerte « Panier abandonné » en ~2 min dans la Vue d'ensemble (ADR-011) |
| Pic de commandes → alerte | `… simulator.py --spike --minutes 1` |
| **Paiement refusé** (carte de test « fonds insuffisants ») → commande annulée, stock rendu (Saga), alerte « Paiement refusé » | à la main, connecté en client : panier → Numéro de carte `4000 0000 0000 9995` → Commander. Carte acceptée : `4242 4242 4242 4242` (ADR-012) |
| **Fraude suspectée** : carte signalée volée (immédiate) ou même client ≥ 3 refus en 5 min (test de cartes) | à la main : commander avec la carte volée `4000 0000 0000 9979`, ou 3 essais avec `4000 0000 0000 9995` en moins de 5 min (le panier est conservé) ; `… simulator.py --card-testing --minutes 1` |
| Échecs de paiement en série, tous clients (prestataire en panne ?) | `… simulator.py --declined-cards --minutes 1` |
| **Démo Commandes : commande payée, commande refusée dont le stock est rendu (Saga), puis panne du service Stock : circuit breaker qui s'ouvre puis se referme** | `.venv\Scripts\python scripts\demo_circuit_breaker.py` (`--service payment` : panne du Paiement) |
| **Compensation Saga qui échoue, rattrapée par le job de réconciliation** (Stock en panne, réservation tardive → stock rendu en ~15 s) | `.venv\Scripts\python scripts\demo_reconciliation.py` |
| **Paiement réussi mais réponse perdue** : commande en attente (202) puis tranchée par le job (paid, ou payment_failed + stock rendu) | `.venv\Scripts\python scripts\demo_payment_uncertain.py` |
| **Kafka arrêté : aucune commande ni aucun événement perdu** (outbox transactionnel) : 3 commandes payées pendant la panne, événements en attente en base, publiés dans l'ordre au retour de Kafka | `.venv\Scripts\python scripts\demo_outbox.py` |
| **Reprise du streaming sans perte ni doublon** | arrêter `stream_job.py` pendant que le simulateur tourne, le relancer, comparer les compteurs (ADR-003) |
| **Même appel, 4 réponses** : sans jeton 401, jeton expiré 401, mauvais rôle 403, bon rôle 200 | `.venv\Scripts\python scripts\demo_jeton_expire.py` |
| 401 / 403 / 201 selon le rôle | `.venv\Scripts\python -m pytest tests\e2e -v` |
| Index : EXPLAIN avant / après, élagage des partitions | `powershell -File scripts\demo-explain.ps1` → `docs\explain-results.txt` |
| Sauvegarde + restauration vérifiée | `.venv\Scripts\python db\backup_restore_test.py` |
| Pipeline Lakehouse complet + catalogue + rapport qualité | `.venv\Scripts\python data\lakehouse\pipeline.py` |
| Delta : historique, version ancienne, RESTORE | `.venv\Scripts\python data\lakehouse\time_travel.py` |
| **Moteur batch** : lancer un job, suivre la file et l'historique, lire le journal | onglet Observabilité (compte admin) → « Traitements par lots » → « Lancer » sur `partition-maintenance` (instantané) ou `lakehouse-pipeline` (~3 min, met le streaming en pause puis le relance) |
| **Saga : paiement refusé → ROLLBACK du stock** (réservation libérée, commande `payment_failed`) | commande payée avec la carte de test « fonds insuffisants » ; `.venv\Scripts\python -m pytest tests\e2e -k payment_failure_releases_stock -v` |
| **Panne volontaire de Spark, reprise sans perte ni doublon** (checkpoint + écritures idempotentes) : la boutique marche pendant la panne, les événements attendent dans Kafka, les alertes manquées apparaissent à la reprise | `.venv\Scripts\python scripts\demo_spark_recovery.py`, puis commander dans le navigateur pendant la panne (cartes 4242 / 9995 / 9979) |
| **Capacité des entrepôts** : une hausse de stock qui dépasserait la capacité est refusée (409 `WAREHOUSE_CAPACITY_EXCEEDED`) ; transfert entre entrepôts en une transaction | Swagger du service Stock http://127.0.0.1:8002/docs → `POST /v1/stock/transfer` (admin, logistique) |
| **Recommandations Neo4j** : une commande payée entre dans le graphe en ~1 s | bloc en bas d'une fiche produit ; `GET /api/v1/recommendations/status` (admin) avant / après une commande ; dans Neo4j Browser : `MATCH (a:Product {product_id: 20})-[r:BOUGHT_WITH]-(b) RETURN a, r, b ORDER BY r.orders DESC LIMIT 10` |

## Tests

| Niveau | Ce qui est vérifié | Prérequis | Commande |
|---|---|---|---|
| Unitaires (56) | JWT/RBAC (401 absent, expiré, mal signé ; 403 rôle ou service), circuit breaker, cartes (Luhn, aucun numéro dans les erreurs), moteur batch, contrats OpenAPI/GraphQL | aucun | `.venv\Scripts\python -m pytest tests\unit -v` |
| Intégration | reprise de la Saga et partitions, sur une base PostgreSQL jetable | PostgreSQL | `.venv\Scripts\python -m pytest tests\integration -v` |
| Bout en bout | parcours complets via la gateway (commandes, Saga, droits, outbox, catalogue, contrat du tableau de bord) | plateforme lancée ; **crée de vraies commandes** | `.venv\Scripts\python -m pytest tests\e2e -v` |
| Charge | survente, débit et intégrité sur une copie de la base ; temps de réponse et quotas des API (rapport : `docs/load-test-report.md`) | plateforme lancée, environ 6 min | `.venv\Scripts\python tests\load\load_test.py` |

Les tests unitaires tournent à chaque push dans GitHub Actions (`.github/workflows/ci.yml`), sans aucun secret.

## Structure

```
contracts/       contrats écrits d'abord : OpenAPI (REST), GraphQL, JSON Schema des événements Kafka
services/        auth, orders, inventory, payment, catalog, recommendation, batch-engine  (FastAPI, une base/un rôle chacun)
libs/            market_common : config, JWT/RBAC, erreurs, logs JSON, métriques, client résilient, événements
data/            producer (simulateur), streaming (Spark), lakehouse (pipeline batch), dashboard-api
gateway/         nginx.conf
db/              migrations SQL, données de démo, historique, test de restauration, démo EXPLAIN
ui/              Angular 22 (signals, composants standalone)
docs/            ADR, catalogue de données, rapports (qualité, EXPLAIN, restauration)
tests/unit/      tests unitaires (JWT/RBAC, circuit breaker, cartes, moteur batch, contrats) : sans service ni base
tests/e2e/       parcours complets via les API
tests/integration/  reprise de la Saga et partitions, sur une base jetable (aucun service à lancer)
platform/        jobs du moteur batch, configuration Kafka, Neo4j, Prometheus (collecte, règles d'alerte), Grafana (provisioning, tableau de bord)
scripts/         lancement des briques, démonstrations, génération des PDF de la documentation (build_pdf.py → docs/pdf/, non versionnés : remis à part)
```

## Sécurité et données personnelles

- Aucun secret dans le code : tout est dans `.env` (ignoré par git). `.env.example` liste les variables.
- Mots de passe bcrypt, JWT 15 min sans donnée personnelle, comptes techniques par clé d'API hachée.
- **Un service ne lit jamais les données d'un autre : il appelle son API.** Chaque service n'a qu'un rôle
  PostgreSQL limité à son schéma (Catalogue : MongoDB seulement). Exemples : Commandes réserve le stock par l'API
  Stock ; Recommandations obtient les achats par `GET /v1/purchases/snapshot` du service Commandes (ADR-008).
- **Pas de clé étrangère entre services : les liens sont vérifiés par le code** (ADR-006). Un produit est vérifié
  par l'API Catalogue avant d'être commandé ou stocké ; seul le service Commandes (compte `orders-svc`, nommé dans
  le JWT) peut réserver, rendre ou confirmer du stock et créer un paiement. Le contrôle de nuit cherche les orphelins.
- Deux exceptions documentées, qui ne sont pas des services : l'**ingestion du Data Lake** (ADR-004) et le
  **contrôle de cohérence** de nuit (ADR-009) lisent `orders`, `inventory` et `payments` avec le rôle `lake_reader`,
  en lecture seule et sans accès à `auth`.
- Dès la zone staging, l'email client devient un code (SHA-256 salé) et le nom n'est pas conservé.
- Recommandations : aucune donnée client dans Neo4j, et l'export du service Commandes n'en contient pas non plus
  (numéro de commande, date, produits). Route réservée aux comptes techniques, absente de la gateway. Voir ADR-008.

## Journaux

- Logs JSON de chaque service dans `logs\<service>.log` (et `.err.log`). À chaque redémarrage, l'ancien journal est
  déplacé dans `logs\archive\<service>_<date>.log` au lieu d'être écrasé ; les archives de plus de 14 jours sont
  effacées (`LOG_RETENTION_DAYS`) : ils contiennent des identifiants d'utilisateurs (RGPD, limitation de conservation).

## Passage en production (étapes suivantes)

Le détail est dans le dossier technique, section 13.

- Observabilité : transporter la trace dans les événements Kafka jusqu'à Spark, stockage durable pour Jaeger (en mémoire
  aujourd'hui), et notification des alertes Grafana par e-mail ou canal d'équipe (Alertmanager).
- Intégration continue (`.github/workflows/ci.yml`) : tests unitaires et contrôle des contrats à chaque push. Les tests
  d'intégration et de bout en bout demandent PostgreSQL ou la plateforme lancée : ils se lancent sur le poste.
- JWT HS256 (RS256 en production, ADR-005). L'outbox livre chaque événement « au moins une fois », et les consommateurs
  écartent les doublons (event_id pour Spark, commande pour Neo4j) : chaque événement ne compte qu'une fois (ADR-010).

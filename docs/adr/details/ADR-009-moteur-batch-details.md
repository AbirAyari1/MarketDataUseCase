# ADR-009 — Moteur batch : un ordonnanceur de jobs maison, à une seule file

> Version détaillée de l'ADR-009 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 4 (Lakehouse) et 3 (plateforme) · **Date** : 08/12/2026

## Contexte
Plusieurs traitements par lots existaient, mais ils se lançaient à la main :
- la sauvegarde PostgreSQL et MongoDB ;
- la création des partitions mensuelles de `orders.orders` ;
- le pipeline Spark du Lakehouse (raw → staging → curated → consumption) ;
- le rechargement complet du graphe Neo4j.

Plusieurs risques en découlaient :
- partitions oubliées : les commandes du mois suivant tombent dans la partition par défaut ;
- aucune sauvegarde récente ;
- Lakehouse périmé ;
- dérive du graphe si un événement Kafka manque.

Le moteur doit tenir les contraintes du poste :
- Windows, sans Docker ;
- environ 16 Go de RAM ;
- jamais deux applications Spark en même temps, car le streaming en est déjà une ;
- poste éteint la nuit.

## Décision
- **Un service `batch-engine` (port 8008)** sur le même socle que les autres :
  - `market_common` pour le JWT et le RBAC, les logs JSON et les métriques ;
  - placé derrière la gateway, sous `/api/v1/batch/`.
- **Les jobs sont déclarés dans un fichier** (`platform/batch/jobs.yaml`), pas dans le code. Pour chaque job, on y fixe :
  - la commande ;
  - la planification (`daily HH:MM`, `every Nm/h` ou `manual`) ;
  - l'enchaînement (`after: <job>`) ;
  - le rattrapage, le délai maximum, le nombre d'essais, le drapeau Spark et la RAM minimale.

  Le fichier est validé au démarrage : job inconnu, cycle dans les `after`, planification illisible. En cas d'erreur, le service refuse de démarrer.
- **Une seule file, un seul job à la fois.** C'est voulu :
  - la RAM ne permet pas deux JVM Spark ;
  - une sauvegarde ne doit pas croiser le pipeline qui lit les mêmes tables.
- **Jobs Spark** :
  - le moteur vérifie d'abord la RAM libre (`min_free_mb`) ;
  - il met ensuite le streaming en pause et lance le job ;
  - à la fin, il relance le streaming. Celui-ci reprend sur son checkpoint, sans perte ni doublon (ADR-003).
- **Rattrapage (`catch_up`)** : si le poste était éteint à 01:30, la sauvegarde part au démarrage suivant du moteur.
- **Échecs** :
  - nouvel essai après 1, puis 5, puis 15 minutes ;
  - un job qui dépasse son délai est tué avec tout son arbre de processus.
- **Historique** : chaque exécution est enregistrée dans la table `batch.job_runs` (migration `011`), avec :
  - le déclencheur : `schedule`, `catchup`, `retry`, `after:<job>` ou `manual:<user_id>` ;
  - l'essai, le statut, la durée et le code de sortie ;
  - la dernière ligne utile du journal.

  Le journal complet est écrit dans `logs/batch/<job>/<horodatage>.log`.
  Le rôle PostgreSQL `batch_svc` n'a de droits que sur le schéma `batch`.
- **Chaque job garde ses propres droits.** Le moteur ne lance que des scripts qui ouvrent leur propre connexion :
  - les partitions sont créées avec le rôle `orders_svc` ;
  - le Lakehouse est lu en lecture seule ;
  - le rechargement du graphe passe par l'API, à travers la gateway, avec le compte technique `batch-svc@services.internal` (rôle `service_account`).
- **Droits sur l'API** :
  - l'analyste consulte les jobs et l'historique ;
  - seul l'admin lance un job ou lit un journal, car un journal technique peut contenir des chemins et des traces.
  - la lecture d'un journal est limitée au dossier `logs/batch`.
- **Observabilité** :
  - métriques `batch_job_last_status`, `batch_job_last_success_timestamp_seconds`, `batch_job_last_duration_seconds`, `batch_job_runs_total` et `batch_queue_length` ;
  - alertes Prometheus **BatchJobFailed** et **BatchJobLate** (aucun succès depuis 26 h) ;
  - panneau « Traitements par lots » dans l'onglet Observabilité, avec un bouton « Lancer » pour l'admin.

## Jobs livrés

| Job | Quand | Rôle |
|---|---|---|
| `partition-maintenance` | 01:00 | crée les partitions du mois courant + 3 ; échoue si la partition par défaut contient des lignes |
| `consistency-check` | 01:15 | compare commandes, paiements et stock (lecture seule), cherche les orphelins (paiement ou réservation sans commande, stock d'un produit absent du catalogue, via l'API Catalogue) ; échoue si une anomalie est trouvée |
| `backup` | 01:30 | `pg_dump` + export MongoDB, vérifié par `pg_restore --list`, 7 sauvegardes gardées |
| `lakehouse-pipeline` | après `backup` | pipeline Spark complet + catalogue de données (Spark, 1,8 Go libres exigés) |
| `reco-graph-rebuild` | 03:30 | rechargement complet du graphe Neo4j (corrige toute dérive du flux) |

## Mesures (premier lancement réel, 08/12/2026)

| Job | Durée |
|---|---|
| partitions | 0,6 s |
| sauvegarde | 2,7 s |
| pipeline Lakehouse | 172 s |
| graphe | 3,8 s (203 100 commandes, 865 paires) |

Le premier lancement a aussi montré trois comportements prévus :
- **Le contrôle de RAM a refusé un lancement.** 2 370 Mo étaient libres pour un seuil initial de 2 500 Mo, et le job a été retenté. Le seuil a ensuite été fixé à 1 800 Mo d'après la mémoire du driver Spark (1 Go).
- **Le streaming a été mis en pause environ 4 minutes, puis relancé.** Il a traité ensuite les 106 événements en attente sans retard résiduel (lag 0).
- **Le graphe a d'abord été refusé (403), puis rechargé.** Le service Recommandations n'avait pas encore été redémarré après l'ajout du rôle `service_account`. L'essai n° 3 a réussi.

## Alternatives écartées
- **Planificateur de tâches Windows** : il ne gère ni enchaînement, ni file unique, ni historique interrogeable, ni métriques. Il est aussi invisible depuis l'interface.
- **Apache Airflow** : c'est la référence, mais il ne tourne pas nativement sous Windows (il faudrait WSL ou Docker). Il ajoute aussi un ordonnanceur, un serveur web et une base de métadonnées, soit plus d'1 Go de RAM pour 5 jobs. Le fichier `jobs.yaml` reprend ses concepts (DAG par `after`, retries, catch-up), ce qui facilite une migration.
- **APScheduler dans chaque service** : la planification serait dispersée, et rien n'empêcherait deux jobs Spark de démarrer ensemble.

## Exception : le contrôle de cohérence lit les schémas de trois services
`consistency-check` (`db/check_consistency.py`) croise `orders`, `payments` et `inventory` en SQL, avec le rôle
`lake_reader` en lecture seule (ADR-004). C'est une entorse assumée à la règle « un service ne lit jamais les
données d'un autre, il appelle son API », pour ces raisons :
- **Ce n'est pas un service** : c'est un outil d'audit de la plateforme, lancé la nuit, qui ne répond à aucune
  requête métier et **n'écrit rien**. Il ne corrige pas : il signale (code de sortie 1 → alerte `BatchJobFailed`) ;
  la correction passe ensuite par les API ou le job de réconciliation de la Saga.
- **Son but est justement de vérifier les services** : s'il passait par leurs API, un défaut d'une API pourrait
  masquer l'anomalie qu'il cherche. Il lit la source.
- **Une photo commune** : comparer commande, paiement et réservation de la même commande demande des lectures
  au même instant ; trois parcours d'API successifs verraient des états différents pendant que la Saga avance.
- **Coût** : par API, il faudrait relire toutes les commandes, tous les paiements et toutes les réservations
  (des centaines de milliers d'appels ou de pages) chaque nuit, pour quelques jointures SQL.

Bornes : lecture seule, aucun accès à `auth`, commandes de moins de 10 minutes ignorées (la Saga peut encore les
traiter), et la liste des contrôles est figée dans le script (pas de SQL libre).
Alternative envisagée pour plus tard : faire le même contrôle dans la zone curated du Lakehouse (même photo,
aucune lecture de la base de production), une fois le pipeline lancé plus d'une fois par jour.

## Conséquences
- Un service de plus, mais léger (environ 70 Mo mesurés), et les traitements de nuit ne dépendent plus d'une personne.
- **Une seule instance du moteur** : la file est en mémoire. Si le moteur s'arrête pendant un job, l'exécution est marquée `failed` (« moteur batch arrêté pendant l'exécution ») au démarrage suivant, puis le rattrapage relance ce qui manque. Avec plusieurs instances, il faudrait un verrou dans PostgreSQL (`pg_advisory_lock`) pour qu'une seule planifie.
- Les heures sont locales. Un changement d'heure peut décaler une exécution d'une heure, ce qui est sans effet pour des jobs quotidiens.
- `start-all.ps1 -NoBatch` démarre le moteur sans planification, pour l'API seule, par exemple pendant une démonstration où l'on ne veut pas de pause du streaming.

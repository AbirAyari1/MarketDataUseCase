# ADR-004 — Lakehouse Delta Lake sur stockage objet S3 (SeaweedFS), 4 zones

> Version détaillée de l'ADR-004 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 4 (logistique — Data Lake) · **Date** : 15/11/2026

## Contexte
Il faut unifier l'analytique (ventes par catégorie et par région, conversion, remplissage des entrepôts)
sans charger les bases transactionnelles, garder l'historique, tracer chaque donnée et protéger les
données personnelles. Le sujet impose un stockage objet (MinIO ou S3), pas un dossier local.

## Options
**Stockage objet**
| Option | Pour | Contre |
|---|---|---|
| MinIO | Référence du sujet | **Plus de binaires publiés** (HTTP 410 sur dl.min.io) : impossible à installer sans Docker |
| **SeaweedFS** (API S3) | Exécutable Windows officiel, compatible S3, authentification par clés | Moins connu ; ports par défaut en conflit (8080) |
| AWS S3 | Service managé | Hors local, coûts, données personnelles hors du poste |

**Format de table** : **Delta Lake** (historique, transactions ACID, RESTORE) vs Apache Iceberg (plus
multi-moteurs) vs Parquet seul (pas de transaction : une écriture interrompue laisse des fichiers à moitié).

## Décision
**SeaweedFS (API S3 sur le port 9000, bucket `lakehouse`) + Delta Lake 4.4 + Spark 4.2** via `s3a://`.
Zones et passage de l'une à l'autre (`data/lakehouse/pipeline.py`) :
1. **raw** — copie brute append-only + `_source`, `_ingested_at`, `_batch_id`. Batch : PostgreSQL (JDBC,
   rôle `lake_reader` en lecture seule, **date de coupure commune** à toutes les tables) et MongoDB.
   Streaming : les 3 topics Kafka en continu (`stream_job.py`).
2. **staging** — typé, dédoublonné, **pseudonymisé** : email → `SHA-256(email + sel)`, nom supprimé (RGPD).
3. **curated** — règles qualité automatiques ; lignes en erreur en `quarantine/` avec les règles violées.
4. **consumption** — agrégats métier pour les équipes.
Catalogue : `catalog.yaml` (source, responsable, description) + génération automatique (version Delta,
lignes, colonnes, date) dans `s3a://lakehouse/_catalog/catalog.json` et `docs/data-catalog.md`.

## Exception à la règle « un service ne lit jamais les données d'un autre »
Les services ne lisent que leur schéma et s'appellent par API (ADR-005, ADR-006, ADR-008). L'ingestion batch,
elle, lit directement `orders`, `inventory` et `payments` avec le rôle `lake_reader`. **Ce n'est pas un service
qui lit les données d'un autre** : c'est la plateforme data qui extrait, comme le ferait un réplica analytique
ou un outil de capture des changements (CDC). Rien ne se sert de ces lectures pour répondre à une requête.

Pourquoi pas les API des services :
- **Volume** : 200 000 commandes et leurs lignes à chaque passage ; des API paginées conçues pour l'interface
  chargeraient les services en production pour un besoin d'analyse.
- **Cohérence** : une **date de coupure commune** à toutes les tables évite les lignes orphelines (défaut réel
  trouvé au premier run, voir plus bas) ; des appels successifs à 3 API ne donnent pas une photo commune.
- **Brut** : la zone raw garde les colonnes telles quelles, y compris celles qu'aucune API n'expose.

Bornes qui gardent l'exception sous contrôle :
- Rôle **en lecture seule** (`default_transaction_read_only`) et **sans accès au schéma `auth`** (comptes, mots de passe).
- Seul le pipeline Lakehouse et le contrôle de cohérence (ADR-009) utilisent ce rôle ; **aucun microservice**.
- La pseudonymisation a lieu dès la zone staging (email haché salé, nom supprimé).
- Le couplage au schéma est assumé et visible : un changement de colonne casse l'ingestion, ce que les règles
  qualité et le job `lakehouse-pipeline` en échec (alerte `BatchJobFailed`) signalent dès la nuit suivante.
- Évolution prévue à plus grande échelle : réplica PostgreSQL dédié à l'analyse, ou CDC (Debezium → Kafka),
  pour ne plus lire la base de production.

## Conséquences
- Retour arrière démontré (`time_travel.py`) : un lot erroné écrase la table, `RESTORE` revient à la version saine.
- La qualité a détecté un vrai défaut au 1er run : 10 lignes de commande orphelines (extraction non cohérente
  pendant que des commandes arrivaient) → corrigé par une date de coupure commune.
- Le sel de pseudonymisation est un secret (`.env`) : le changer casserait les jointures historiques.
- Petits fichiers : le streaming écrit toutes les 30 s → prévoir `OPTIMIZE` / compaction quotidienne.
- Plan B : basculer vers MinIO ou S3 ne change que l'endpoint et les clés (`S3_ENDPOINT`), le code est le même.

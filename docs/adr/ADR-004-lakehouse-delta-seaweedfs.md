# ADR-004 — Lakehouse Delta Lake sur stockage objet S3 (SeaweedFS), 4 zones

**Statut** : acceptée · **Volet** : 2 (Data Lake & Lakehouse) · **Date** : 15/11/2026
· Version détaillée (exception de lecture, mesures) : [details/](details/ADR-004-lakehouse-delta-seaweedfs-details.md)

## Contexte
Il faut une analytique unifiée (ventes par catégorie et région, conversion, remplissage des entrepôts) sans
charger les bases transactionnelles, avec l'historique des données, leur traçabilité et la protection des données
personnelles. Le sujet impose un stockage objet (MinIO ou S3), pas un dossier local. Poste Windows, sans Docker.

## Options
| Option | Pour | Contre |
|---|---|---|
| MinIO | Référence du sujet | Plus de binaires publiés (HTTP 410) : impossible à installer sans Docker |
| **SeaweedFS** (API S3) | Exécutable Windows officiel, compatible S3, clés d'accès | Moins connu ; port 8080 par défaut déjà pris |
| AWS S3 | Service managé | Hors local, coûts, données personnelles hors du poste |

Format de table : **Delta Lake** (historique, ACID, `RESTORE`) contre Apache Iceberg (plus multi-moteurs, mais
moins intégré à Spark sur ce poste) et Parquet seul (sans transaction, une écriture interrompue laisse des fichiers
à moitié écrits).

## Décision
**SeaweedFS (S3 sur le port 9000, bucket `lakehouse`) + Delta Lake 4.4 + Spark 4.2**, accès en `s3a://`.
Passage d'une zone à l'autre (`data/lakehouse/pipeline.py`) :
1. **raw** : copie brute en ajout seul, avec `_source`, `_ingested_at` et `_batch_id`. Batch depuis PostgreSQL
   (rôle `lake_reader` en lecture seule, même date de coupure pour toutes les tables) et MongoDB ; streaming
   depuis les 3 topics Kafka.
2. **staging** : typé, dédoublonné, **pseudonymisé** (email → SHA-256 salé, nom supprimé).
3. **curated** : règles qualité automatiques (vide, doublon, valeurs normales) ; les lignes en erreur partent en
   `quarantine/` avec les règles violées.
4. **consumption** : agrégats pour les équipes (`warehouse_fill`, ventes, entonnoir).

Catalogue : `catalog.yaml` (source, responsable) complété automatiquement (version Delta, lignes, date) dans
`_catalog/catalog.json` et `docs/data-catalog.md`.

**CAP/BASE** : le lake est une copie analytique, **cohérente à terme** (BASE). Les chiffres ont jusqu'à un jour de
retard en batch et 30 s en streaming. L'exactitude immédiate reste dans PostgreSQL.

## Conséquences
- Retour arrière démontré (`time_travel.py`) : un lot erroné écrase la table, `RESTORE` revient à la version saine.
- Au premier passage, la qualité a trouvé 10 lignes de commande orphelines (extraction faite pendant que des
  commandes arrivaient). Corrigé par une date de coupure commune.
- Exception assumée : l'ingestion lit les schémas des services, en lecture seule et sans accès à `auth`, comme le
  ferait un réplica analytique. Aucun microservice ne le fait (détails dans la version longue).
- Risques : le sel de pseudonymisation est un secret, et le changer casse les jointures historiques ; le streaming
  écrit beaucoup de petits fichiers, d'où une compaction (`OPTIMIZE`) à prévoir.
- **Plan B** : passer à MinIO ou à AWS S3 ne change que `S3_ENDPOINT` et les clés. À grande échelle, un réplica
  PostgreSQL ou la capture des changements (Debezium) remplacerait la lecture de la base de production.

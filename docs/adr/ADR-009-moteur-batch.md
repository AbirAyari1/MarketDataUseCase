# ADR-009 — Moteur batch : un ordonnanceur de jobs maison, à une seule file

**Statut** : acceptée · **Volets** : 2 (Lakehouse) et 3 (plateforme) · **Date** : 08/12/2026
· Version détaillée (jobs, mesures, contrôle de cohérence) : [details/](details/ADR-009-moteur-batch-details.md)

## Contexte
Plusieurs traitements par lots se lançaient à la main : la sauvegarde PostgreSQL et MongoDB, les partitions
mensuelles des commandes, le pipeline Spark du Lakehouse et le rechargement du graphe Neo4j. Risques : partitions
oubliées, pas de sauvegarde récente, lake périmé. Contraintes : Windows sans Docker, environ 16 Go de mémoire,
**jamais deux applications Spark en même temps** (le streaming en est déjà une), poste éteint la nuit.

## Options
| Option | Pour | Contre |
|---|---|---|
| Planificateur de tâches Windows | Déjà installé | Ni enchaînement, ni file unique, ni historique, ni métriques |
| Apache Airflow | La référence du marché | Pas natif sous Windows (WSL ou Docker), plus d'1 Go de mémoire pour 5 jobs |
| Planification dans chaque service | Rien de nouveau à déployer | Dispersée ; rien n'empêche deux jobs Spark de démarrer ensemble |
| **Ordonnanceur maison, une seule file** | Léger, surveillé, adapté aux contraintes | Du code à maintenir |

## Décision
- **Un service `batch-engine`** (port 8008), sur le même socle que les autres (JWT, logs JSON, métriques), derrière
  la gateway.
- **Jobs déclarés dans un fichier** (`platform/batch/jobs.yaml`) : commande, horaire, enchaînement (`after`),
  rattrapage, nombre d'essais et mémoire minimale. Le fichier est validé au démarrage.
- **Une seule file, un seul job à la fois.** Avant un job Spark, le moteur vérifie la mémoire libre (1,8 Go), met le
  streaming en pause, puis le relance ; celui-ci reprend sur son checkpoint, sans perte (ADR-003).
- **Rattrapage** : un job manqué parce que le poste était éteint part au démarrage suivant. Nouvel essai après 1,
  5 puis 15 min.
- **Droits** : l'analyste consulte, seul l'admin lance un job ou lit un journal. Chaque job garde ses propres droits.
- **Observabilité** : historique en base (`batch.job_runs`), métriques Prometheus, alertes `BatchJobFailed` et
  `BatchJobLate` (aucun succès depuis 26 h), panneau dans l'onglet Observabilité.

**CAP/BASE** : les traitements de nuit visent l'**exactitude** plutôt que la rapidité. Un seul job à la fois, et un
job refusé faute de mémoire vaut mieux qu'un streaming qui plante.

## Conséquences
- Un service de plus, mais léger (environ 70 Mo mesurés). Les traitements de nuit ne dépendent plus d'une personne.
- Premier lancement réel : pipeline Lakehouse en 172 s, streaming en pause environ 4 min puis revenu à un lag nul.
- Risque : la file est en mémoire, donc une seule instance. Un job interrompu est marqué en échec au redémarrage,
  puis rattrapé.
- Exception assumée : le contrôle de cohérence de nuit lit trois schémas en lecture seule, pour comparer commandes,
  paiements et stock sur une même photo.
- **Plan B** : migrer vers Airflow si la plateforme passe sur Linux ou Kubernetes. `jobs.yaml` reprend déjà ses
  notions (enchaînement, essais, rattrapage).

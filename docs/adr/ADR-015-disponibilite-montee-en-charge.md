# ADR-015 — Disponibilité et montée en charge : ce que tient le prototype, ce que demande la production

**Statut** : acceptée · **Volets** : 1, 2, 3 et 4 · **Date** : 17/12/2026

## Contexte
Market doit absorber les pics (soldes, Black Friday) et continuer de vendre quand un composant tombe. Le prototype
tourne sur un seul poste : une vraie redondance y est impossible, car la panne du poste arrête tout. Il faut donc
décider ce que l'on garantit dès maintenant, et préparer le passage à plusieurs machines sans réécrire le code.

## Options
| Option | Pour | Contre |
|---|---|---|
| Doubler chaque composant sur le poste | Ressemble à la production | Fausse redondance : même machine, même disque ; mémoire insuffisante |
| Ne rien prévoir | Simple | Une panne de Kafka ou du Paiement arrêterait les ventes |
| **Tolérer les pannes dans le code, répliquer en production** | Testable aujourd'hui, et le code ne change pas ensuite | PostgreSQL reste un point unique jusqu'à la réplication |

## Décision
- **Maintenant : une panne reste locale.** Outbox (Kafka arrêté), circuit breaker et Saga (Paiement arrêté), checkpoint
  (Spark arrêté), réponse 503 isolée (Neo4j arrêté). Les trois premiers cas ont un script de démonstration.
- **Services sans état** : leurs données sont en base ou dans le stockage S3. On peut donc lancer plusieurs instances
  derrière NGINX, après avoir réglé les deux points ci-dessous.
- **En production**, composant par composant :

| Composant | Cible | Effet d'une panne de machine |
|---|---|---|
| PostgreSQL | Un primaire et deux réplicas, bascule automatique (Patroni), archivage WAL | Reprise en moins d'une minute visée |
| Kafka | 3 brokers, réplication 3, `min.insync.replicas=2` | Aucun message confirmé perdu |
| MongoDB | Replica set de 3 nœuds | Nouvelle élection, lecture maintenue |
| Services, NGINX | 2 instances au moins, sur deux machines | Trafic envoyé aux instances restantes |
| Spark, stockage S3 | Cluster avec exécuteurs remplaçables ; stockage répliqué | Reprise sur le checkpoint |

**CAP/BASE** : PostgreSQL reste **CP**. Pendant une bascule, on refuse des commandes quelques secondes plutôt que
d'en accepter deux versions. Le catalogue et les recommandations restent disponibles.

## Conséquences
- Ordre de montée en charge : plus d'instances de service, puis réplicas de lecture, puis partitions Kafka et exécuteurs
  Spark, enfin un serveur par schéma. Le découpage actuel (un schéma par service, topics partitionnés) le permet.
- Étape préalable à plusieurs instances : le relais outbox et la réconciliation ont besoin d'un verrou
  (`pg_advisory_lock`) ; la limite de débit doit être partagée entre les gateways.
- Mesuré (`docs/load-test-report.md`) : ouvrir une connexion PostgreSQL est coûteux. Les services ont donc un pool, et
  Spark garde ses connexions ouvertes. PgBouncer compléterait l'ensemble en production.
- Les cibles de production ci-dessus sont un plan : elles se valident sur plusieurs machines, avant la mise en service.
- **Plan B** : des services managés (base, Kafka, stockage objet), si l'équipe n'a pas d'astreinte.

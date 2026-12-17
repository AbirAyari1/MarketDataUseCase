# ADR-010 — Outbox transactionnel pour les événements Kafka

**Statut** : acceptée · **Volets** : 3 (plateforme) et 4 (temps réel) · **Date** : 08/12/2026 · **Remplace** la limite notée dans ADR-006
· Version détaillée (relais, mesures, tests) : [details/](details/ADR-010-outbox-transactionnel-details.md)

## Contexte
Les services Commandes et Stock publiaient leurs événements dans Kafka **juste après le commit** en base. Deux
écritures dans deux systèmes, sans transaction commune : si Kafka était arrêté, ou si le service s'arrêtait entre
le commit et l'envoi, la commande existait mais son événement était perdu. Le streaming, le Data Lake et le graphe
Neo4j ne la voyaient jamais. La question à résoudre : « et si Kafka tombe ? ».

## Options
| Option | Pour | Contre |
|---|---|---|
| Publier après le commit (avant) | Simple | Événement perdu si Kafka ou le service tombe au mauvais moment |
| Publier avant le commit | — | Publie des écritures ensuite annulées : pire |
| Transactions Kafka | Atomicité côté Kafka | Ne couvrent pas PostgreSQL, alors que le problème vient des deux systèmes |
| Debezium (lecture du journal PostgreSQL) | Solution de référence | Kafka Connect et environ 1 Go de mémoire en plus, trop lourd pour le poste |
| **Outbox + relais** | Même transaction que la donnée, aucun composant en plus | Une table et un relais par service |

## Décision
- **Une table `outbox` dans le schéma de chaque service** (`orders.outbox`, `inventory.outbox`). L'événement y est
  écrit **dans la même transaction** que la donnée : un commit enregistre les deux, un rollback aucun des deux.
- **Un relais par service** (`market_common/outbox.py`) lit les lignes en attente dans l'ordre, les envoie à Kafka et
  **attend l'accusé** (`acks=all`, producteur idempotent) avant de les marquer publiées. L'ordre est gardé par clé.
- **Kafka indisponible** : les lignes attendent en base, et le relais réessaie (1 s, 2 s, 4 s… jusqu'à 30 s). Les API
  ne dépendent plus du tout de Kafka.
- **Surveillance** : métriques `outbox_pending_events` et `outbox_oldest_pending_seconds`, alerte `OutboxBacklog`
  au-delà de 60 s d'attente. Purge des lignes publiées après 72 h.

**CAP/BASE** : la commande reste **exacte** dans PostgreSQL (ACID), et les consommateurs sont **cohérents à terme**.
La garantie est « au moins une fois » : un événement peut être renvoyé, mais jamais perdu. Les consommateurs
écartent les doublons (par `event_id` pour Spark, par commande pour Neo4j) : chaque événement ne compte qu'une fois.

## Conséquences
- Démontré (`scripts/demo_outbox.py`) : Kafka arrêté, 3 commandes payées normalement, leurs événements attendent en
  base ; Kafka relancé en 24 s, l'outbox se vide, dans l'ordre, et Spark revient à un lag nul.
- Délai de publication en temps normal : 0,15 s en moyenne.
- Coût : une ligne de plus par écriture métier, purgée après 72 h.
- Risque : avec plusieurs instances d'un service, deux relais pourraient publier en désordre ; il faudrait un verrou
  PostgreSQL (`pg_advisory_lock`).
- **Plan B** : à plus grande échelle, Debezium lirait cette même table `outbox`. Les services n'auraient rien à
  changer.

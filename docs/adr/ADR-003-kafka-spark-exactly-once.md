# ADR-003 — Kafka + Spark Structured Streaming, garantie exactly-once de bout en bout

**Statut** : acceptée · **Volet** : 4 (temps réel) · **Date** : 15/11/2026, veille mise à jour le 17/12/2026

## Contexte
Il faut voir l'activité en direct et lever des alertes en quelques secondes : rupture proche sur des pièces
uniques, entrepôt au-delà de 90 %, échecs de paiement en rafale (fraude), pics de commandes, paniers
abandonnés. Chaque commande doit être **comptée une seule fois**, même après une panne du traitement.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Kafka + Spark Structured Streaming** | Fenêtres, watermark, état, checkpoint ; même moteur que le batch du Lakehouse ; écrit en Delta | JVM lourde (~1,7 Go en local), micro-batch (environ 1 s, pas événement par événement) |
| Kafka + Flink | Vraie latence événement par événement, état très performant | Deuxième moteur à maîtriser et à opérer, pas utilisé pour le batch |
| Kafka Streams | Simple bibliothèque Java, sans cluster de calcul | Java seulement, pas de batch du lake, pas d'écriture Delta |
| Polling SQL toutes les N secondes | Simple | Charge la base transactionnelle, pas de fenêtre ni d'état, pas de rejeu |

## Décision
**Kafka 4.4 (KRaft, sans ZooKeeper) + Spark 4.2 Structured Streaming**, en micro-batchs : Kafka est consulté toutes les 200 ms.
- Topics : `order-events` (clé `order_id`, 3 partitions), `clickstream-events` (clé `session_id`, 6),
  `stock-events` (clé `warehouse_id`, 3 — un entrepôt = une partition, ordre garanti par entrepôt).
- Producteurs **idempotents** (`enable.idempotence`, `acks=all`), événements publiés par l'**outbox transactionnel** (ADR-010) : jamais perdus si Kafka est arrêté.
- Fenêtre fixe de 1 min, **watermark 2 min** (retard maximum accepté), dédoublonnage par `event_id` ;
  fenêtre de **session** pour les paniers abandonnés (2 min en démo, 30 min en production).

**Exactly-once = chaque événement compte une seule fois dans le résultat**, même si Kafka le livre deux fois : (1) le **checkpoint** enregistre offsets Kafka et état des fenêtres
avant de valider un micro-batch ; (2) après une panne, Spark rejoue le batch non validé ; (3) les sinks sont
**idempotents** : UPSERT de la valeur complète d'une fenêtre (pas d'incrément), alertes à identifiant
déterministe (`ON CONFLICT DO NOTHING`), sink Delta transactionnel. Rejouer = même résultat.
**Vérifié** : job tué pendant un trafic continu puis relancé → 175 événements `order_created` dans Kafka,
175 comptés par Spark, aucune perte ni doublon.

**CAP/BASE** : les chiffres temps réel sont **cohérents à terme** (BASE, une à quelques secondes de retard), mais exacts
une fois calculés : ni perte ni doublon. Kafka garde les messages tant que Spark est arrêté (disponibilité de l'ingestion).

## Conséquences
- **Latence mesurée** le 17/12/2026, alerte de paiement refusé : 0,8 s en médiane, 1,3 s au p95 (17 alertes), pour 2 s visées.
  Deux leviers : consultation toutes les 200 ms, et connexion PostgreSQL gardée ouverte, rouverte seule après une coupure (testé).
- Flink reste l'option si un besoin descend nettement sous la seconde.
- **Veille** : le *Real-Time Mode* de Spark descend sous les 100 ms, mais la documentation de Spark 4.2 le limite aux
  traitements sans état, alors que nos alertes ont besoin de fenêtres et d'état. À réévaluer à chaque version.
- Surveillance du flux exposée par le job (Prometheus, port 8010) : messages/s, lag Kafka, durée des batchs.
- Sous Windows : une petite classe Java remplace `winutils.exe`, trop lent.
- Plan B : si le lag grimpe, ajouter des partitions et des cœurs (`local[N]`), puis un vrai cluster.

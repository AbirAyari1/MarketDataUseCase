# ADR-003 — Kafka + Spark Structured Streaming, garantie exactly-once de bout en bout

**Statut** : acceptée · **Volet** : 4 (temps réel) · **Date** : 15/11/2026, veille mise à jour le 17/12/2026

## Contexte
Il faut voir l'activité en direct et lever des alertes en quelques secondes : rupture proche sur des pièces
uniques, entrepôt au-delà de 90 %, échecs de paiement en rafale (fraude), pics de commandes, paniers
abandonnés. Chaque commande doit être **comptée une seule fois**, même après une panne du traitement.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Kafka + Spark Structured Streaming** | Fenêtres, watermark, état, checkpoint ; même moteur que le batch du Lakehouse ; écrit en Delta | JVM lourde (~1,7 Go en local), micro-batch (latence de quelques secondes) |
| Kafka + Flink | Vraie latence événement par événement, état très performant | Deuxième moteur à maîtriser et à opérer, pas utilisé pour le batch |
| Kafka Streams | Simple bibliothèque Java, sans cluster de calcul | Java seulement, pas de batch du lake, pas d'écriture Delta |
| Polling SQL toutes les N secondes | Simple | Charge la base transactionnelle, pas de fenêtre ni d'état, pas de rejeu |

## Décision
**Kafka 4.4 (KRaft, sans ZooKeeper) + Spark 4.2 Structured Streaming**, micro-batch de 1 s.
- Topics : `order-events` (clé `order_id`, 3 partitions), `clickstream-events` (clé `session_id`, 6),
  `stock-events` (clé `warehouse_id`, 3 — un entrepôt = une partition, ordre garanti par entrepôt).
- Producteurs **idempotents** (`enable.idempotence`, `acks=all`), événements publiés par l'**outbox transactionnel** (ADR-010) : jamais perdus si Kafka est arrêté.
- Fenêtre fixe de 1 min, **watermark 2 min** (retard maximum accepté), dédoublonnage par `event_id` ;
  fenêtre de **session** pour les paniers abandonnés (2 min en démo, 30 min en production).

**Comment l'exactly-once est garanti** : (1) le **checkpoint** enregistre offsets Kafka et état des fenêtres
avant de valider un micro-batch ; (2) après une panne, Spark rejoue le batch non validé ; (3) les sinks sont
**idempotents** : UPSERT de la valeur complète d'une fenêtre (pas d'incrément), alertes à identifiant
déterministe (`ON CONFLICT DO NOTHING`), sink Delta transactionnel. Rejouer = même résultat.
**Vérifié** : job tué pendant un trafic continu puis relancé → 175 événements `order_created` dans Kafka,
175 comptés par Spark, aucune perte ni doublon.

**CAP/BASE** : les chiffres temps réel sont **cohérents à terme** (BASE, quelques secondes de retard), mais exacts
une fois calculés : ni perte ni doublon. Kafka garde les messages tant que Spark est arrêté (disponibilité de l'ingestion).

## Conséquences
- Latence de bout en bout de quelques secondes (micro-batch 1 s + watermark pour les fenêtres) : adapté aux
  rôles logistique et admin. Pour le paiement (p99 < 2 s visé), on passerait à Flink.
- **Veille** : le *Real-Time Mode* de Spark descend sous les 100 ms, mais la documentation de Spark 4.2 le limite aux
  traitements sans état, alors que nos alertes ont besoin de fenêtres et d'état. À réévaluer à chaque version.
- Surveillance du flux exposée par le job (Prometheus, port 8010) : messages/s, lag Kafka, durée des batchs.
- Sous Windows : une petite classe Java remplace `winutils.exe`, trop lent (micro-batch de plus d'une minute avant).
- Plan B : si le lag grimpe, ajouter des partitions et des cœurs (`local[N]`), puis un vrai cluster.

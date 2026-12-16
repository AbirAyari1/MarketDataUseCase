# ADR-010 — Outbox transactionnel pour les événements Kafka

> Version détaillée de l'ADR-010 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 3 (plateforme) et 4 (temps réel) · **Date** : 08/12/2026 · **Remplace** la limite notée dans ADR-006

## Contexte
Les services Commandes et Stock publiaient leurs événements dans Kafka **juste après le commit** en base, sans attendre l'accusé. Deux écritures, dans deux systèmes différents, sans transaction commune :
- **Kafka arrêté ou lent** : la commande était enregistrée et payée, mais son événement était perdu (seulement compté dans `events_publish_failures_total`).
  - Le streaming ne la comptait pas, et les alertes temps réel ne la voyaient pas.
  - Le Data Lake (zone raw) ne la recevait pas.
  - Le graphe Neo4j ne l'apprenait qu'au rechargement de la nuit.
- **Service arrêté entre le commit et l'envoi** : même perte, sans aucune trace.

C'est la question classique « et si Kafka tombe ? ». Elle était notée comme limite dans ADR-006.

## Décision
- **Une table `outbox` dans le schéma de chaque service** (`orders.outbox`, `inventory.outbox`, migration `012`). L'événement y est écrit **dans la même transaction** que la donnée métier :
  - la commande et son `order_created` ;
  - le changement de statut et son `order_paid` ou `order_payment_failed` ;
  - la réservation et ses `stock_reserved`.

  Un commit enregistre les deux, un rollback n'enregistre aucun des deux. Une réservation refusée ne laisse donc aucun événement de stock, ce qui est vérifié par un test.
- **Un relais par service** (`market_common/outbox.py`), dans un fil de fond :
  - il est réveillé juste après chaque commit qui a écrit un événement, et toutes les 2 s sinon ;
  - il lit les lignes en attente dans l'ordre (`id`), en lots de 200, avec `FOR UPDATE SKIP LOCKED` ;
  - il les envoie à Kafka et **attend l'accusé** (`acks=all`, producteur idempotent) ;
  - il ne marque publiées que les lignes acquittées **en tête de lot, sans trou**. Le reste est renvoyé au tour suivant, ce qui garde l'ordre par clé (une commande, un entrepôt).
- **Kafka indisponible** : les lignes restent en base. Le relais réessaie après 1 s, puis 2 s, 4 s… jusqu'à 30 s. Les API, elles, ne dépendent plus du tout de Kafka.
- **Garantie : au moins une fois.** Un crash entre l'accusé de Kafka et le marquage en base renvoie l'événement. Les consommateurs sont déjà idempotents :
  - le streaming Spark (ADR-003) et la zone staging du Lakehouse dédoublonnent par `event_id` ; l'`event_id` est enregistré dans la ligne, donc il est le même à chaque renvoi ;
  - les événements de stock portent l'état complet de la ligne, donc un doublon réécrit la même valeur ;
  - Neo4j compte une commande une seule fois (nœud `:Purchase`, ADR-008).
- **Purge** : les lignes publiées depuis plus de 72 h sont supprimées (`OUTBOX_RETENTION_HOURS`).
- **Observabilité** :
  - métriques `outbox_pending_events`, `outbox_oldest_pending_seconds`, `outbox_relayed_total` et `outbox_relay_failures_total` ;
  - alerte Prometheus **OutboxBacklog** quand un événement attend depuis plus de 60 s.

## Mesures (08/12/2026)
- **Délai de publication en régime normal** : 0,15 s en moyenne, 0,5 s au plus, sur les premiers événements. Les mesures partent du début de la transaction, donc elles surestiment le délai.
- **Démonstration `scripts/demo_outbox.py`** :
  - Kafka est arrêté, puis 3 commandes sont passées. Elles sont payées (HTTP 201, en 80 à 470 ms) et leurs 6 + 6 événements attendent en base.
  - Kafka est relancé en 24 s, et l'outbox se vide aussitôt.
  - En relisant `order-events` depuis la position notée avant la panne, on trouve `order_created → order_paid` pour chaque commande, dans l'ordre.
  - Spark revient à un retard nul et le graphe Neo4j compte les 3 achats.
- **Tests e2e** (`tests/e2e/test_outbox.py`) :
  - commande payée : ses événements dans l'ordre ;
  - paiement refusé : `stock_reserved` puis `stock_released` dans Kafka (le rollback de la Saga est visible par les consommateurs) ;
  - réservation refusée : aucun événement de stock ;
  - l'outbox se vide.

## Alternatives écartées
- **Debezium (CDC sur le journal PostgreSQL)** : c'est la solution de référence pour lire l'outbox. Mais elle demande Kafka Connect, une JVM de plus (environ 1 Go) et la réplication logique. C'est trop lourd pour le poste, et Debezium n'apporterait ici que la lecture de la table, qui est déjà faite par le relais.
- **Transactions Kafka** : elles ne couvrent pas PostgreSQL, et le problème est précisément d'avoir deux systèmes.
- **Publier avant le commit** : on publierait des événements pour des écritures ensuite annulées, ce qui est pire.

## Conséquences
- Chaque écriture métier ajoute une ligne en base (quelques centaines d'octets), purgée après 72 h.
- Les API sont un peu plus rapides et ne dépendent plus de Kafka : plus aucun appel Kafka dans le chemin d'une requête.
- **Ordre** : il est garanti par clé, tant qu'un seul relais tourne par service, ce qui est le cas ici (un processus par service). Avec plusieurs instances, il faudrait un verrou (`pg_advisory_lock`) pour qu'un seul relais publie.
- **Limite connue, inchangée en ordre de grandeur** : `event_time` est fixé quelques millisecondes avant le commit. Pendant un rechargement du graphe Neo4j, une commande payée dans ces quelques millisecondes autour de la photo PostgreSQL peut être comptée une fois de trop ou une fois de moins. Le rechargement de nuit par le moteur batch (ADR-009) corrige cette dérive.

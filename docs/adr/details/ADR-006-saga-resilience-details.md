# ADR-006 — Saga orchestrée, idempotence et résilience entre microservices

> Version détaillée de l'ADR-006 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 3 · **Date** : 15/11/2026

## Contexte
Une commande touche trois services qui ont chacun leur base : Stock, Paiement, Commandes. Il n'y a pas de
transaction distribuée. Un client peut renvoyer la même demande (double clic, réseau coupé). Un service
peut tomber sans entraîner les autres.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Saga orchestrée** (Commandes pilote) | Déroulé lisible en un endroit, compensation explicite, facile à démontrer | Le service Commandes connaît les autres |
| Saga chorégraphiée (événements Kafka) | Découplage fort | Flux difficile à suivre et à déboguer ; Kafka devient indispensable au parcours d'achat |
| Transaction distribuée (2PC) | Atomicité stricte | Verrous longs, non supportée entre PostgreSQL et MongoDB, fragile |

## Décision
**Saga orchestrée par le service Commandes** :
1. prix relus dans le Catalogue → 2. commande + lignes + clé d'idempotence en **une** transaction (`pending`)
→ 3. réservation du stock (tout ou rien) → 4. paiement → 5a. succès : stock confirmé, `paid` ;
5b. refus ou paiement injoignable : **compensation** `POST /v1/stock/release`, `payment_failed`.

**Idempotence** : en-tête `Idempotency-Key` obligatoire ; la même clé renvoie la même commande (200) et ne
réserve qu'une fois ; la clé du paiement est dérivée (`uuid5(clé, "payment")`) → jamais encaissé deux fois ;
reserve/release/commit sont idempotents par `order_id`.

**Résilience** (`libs/market_common/resilience.py`) : **timeout** 2 s ; **retry** avec attente croissante,
seulement pour les appels sans effet de bord ou idempotents ; **circuit breaker** (3 échecs → ouvert 15 s →
appel d'essai) ; **bulkhead** (10 appels simultanés max par service cible).

## Liens entre services sans clé étrangère (ajout du 11/12/2026)
Une commande touche 3 schémas (`orders`, `inventory`, `payments`) et un catalogue MongoDB : aucune clé
étrangère ne peut relier `order_id` ou `product_id` d'un service à l'autre. **C'est le code qui garantit ces liens**,
selon une règle simple : *le service qui possède un identifiant est le seul à pouvoir le faire exister ailleurs.*

| Lien | Propriétaire | Garantie |
|---|---|---|
| `product_id` dans une commande | Catalogue | Commandes lit chaque produit par l'API Catalogue avant d'écrire : inconnu ou archivé → 404, devises contrôlées |
| `product_id` dans le stock | Catalogue | `POST /v1/stock` vérifie le produit par l'API Catalogue (inconnu ou archivé → 404 `PRODUCT_NOT_FOUND`, Catalogue en panne → 503). Exception : l'appelant **est** `catalog-svc`, propriétaire de l'identifiant (création d'un produit) |
| `product_id` dans une réservation | Catalogue / Stock | produit sans aucune ligne de stock → **404 `PRODUCT_NOT_FOUND`** (plus un 409 « rupture » trompeur) ; la Saga annule la commande |
| `order_id` dans une réservation | Commandes | reserve / release / commit n'acceptent que le compte **`orders-svc`** (et `admin`) |
| `order_id` + montant d'un paiement | Commandes | `POST /v1/payments` n'accepte que **`orders-svc`** (et `admin`) |
| `order_id` dans l'export des achats | Commandes | `GET /v1/purchases/snapshot` n'accepte que **`reco-svc`** |

**Comment un service reconnaît l'appelant** : le JWT d'un compte technique porte désormais un claim `svc` (nom
du compte, ex. `orders-svc`), émis par le service Auth à partir de la clé d'API. La dépendance commune
`require_callers(*rôles, services=(...))` (`market_common/security.py`) accepte des rôles de personnes et des
comptes techniques **nommés**. Avant, tout compte `service_account` (catalogue, tableau de bord, simulateur…)
pouvait rendre le stock d'une vraie commande ou créer un paiement pour un `order_id` inventé.

**Pourquoi pas un rappel de l'API Commandes par Stock et Paiement** (« cette commande existe-t-elle ? ») : un
aller-retour de plus à chaque étape de la Saga, une dépendance circulaire Commandes ↔ Stock, et une panne de
Commandes bloquerait aussi la compensation. Restreindre l'appelant au propriétaire de l'identifiant donne la même
garantie sans appel réseau.

**Filet de sécurité, après coup** : le job de nuit `consistency-check` (ADR-009) cherche aussi les orphelins :
paiement ou réservation pour une commande inexistante, stock pour un produit absent du catalogue (ce dernier par
l'API Catalogue, avec le compte `batch-svc`). Premier passage : 0 orphelin.

**À l'intérieur d'un service, c'est la base qui garantit** (migration 015) : `reservations (product_id,
warehouse_id) → stock` et `idempotency_keys (order_id, order_created_at) → orders` s'ajoutent aux clés existantes.
Seule `saga_compensations → orders` reste sans clé (la date de la commande, clé de partition, n'y est pas stockée).

Vérifié par `tests/e2e/test_service_links.py` (11 cas, aucune écriture : chaque appel est refusé avant).

## Échéance des paiements et remboursement (ajout du 11/12/2026, suite de la commande 402010)
**Incident** : commande 402010 (08/12/2026 21:17, simulation sous forte charge). Appel au Paiement abandonné après
2 s ; la Saga de l'époque a conclu « pas envoyé », rendu le stock et passé la commande en `payment_failed`. Le Paiement,
saturé, a enregistré le paiement **0,4 s plus tard** : client débité de 46,70 € pour une commande en échec. Le
traitement du paiement incertain (pending 202 + job qui relit le paiement par sa clé, 60 s de délai de sécurité) a été
livré 36 min après ; il couvre ce cas, sauf si le Paiement traite une demande plus de 60 s après son envoi.

**Décision** : chaque demande de paiement porte une **échéance** (`X-Request-Deadline` = envoi + `PAYMENT_DEADLINE_S`,
30 s). Après l'échéance, le Paiement refuse une nouvelle demande **sans rien écrire** (409 `DEADLINE_EXCEEDED`) ; la
Saga la traite comme un refus certain. Le job attend `RECONCILE_GRACE_S` (60 s) > échéance + 15 s, **vérifié au
démarrage** du service Commandes : quand il conclut « aucun paiement », aucun ne peut plus apparaître. Les horloges
sont celles d'une même machine ; sur plusieurs machines, il faudrait les synchroniser (NTP) et garder la marge.

**Remboursement** : statut `refunded` (migration 016), `POST /v1/payments/{id}/refund` (admin, idempotent, motif
obligatoire, rien n'est effacé). Le paiement 1636 de la commande 402010 a été remboursé le 11/12/2026 ; le contrôle de
nuit (qui vérifie aussi « remboursé alors que la commande est payée ») est revenu à 0 anomalie.
On a préféré rembourser plutôt qu'honorer la commande : le client avait vu un échec ; lui livrer après coup un achat
qu'il croit annulé serait plus surprenant qu'un remboursement.

**Journaux** : les scripts de lancement écrasaient `logs\<service>.log` à chaque redémarrage, ce qui a empêché de
lire les traces de l'incident. L'ancien journal est désormais archivé (`logs\archive`, 14 jours, `scripts\log-archive.ps1`).

## Conséquences
- Démontré (`scripts/demo_circuit_breaker.py`) : Paiement arrêté → 1re commande 7 s (timeout + retry), puis
  circuit ouvert → **échec en ~70 ms** ; chaque commande reste cohérente (stock rendu) ; Paiement relancé →
  circuit refermé.
- **Compensation qui échoue → job de réconciliation** (ajouté le 08/12/2026). Observé sous charge (simulateur
  à 5 sessions/s) : Stock ne répond pas à temps, la commande est annulée, la compensation échoue aussi, puis
  la réservation partie avant le timeout est écrite quand même → 5 pièces bloquées sur 4 commandes annulées,
  sans que rien ne les rende. Deux défauts : l'échec de compensation n'était que journalisé, et un « rien à
  rendre » (404) juste après un timeout de réservation était pris pour une preuve.
  Correction : toute compensation non confirmée est **enregistrée dans la même base que la commande**
  (`orders.saga_compensations`, migration 009), y compris un 404 après un timeout de réservation ; un job du
  service Commandes la rejoue toutes les 10 s (attente doublée après chaque échec, plafond 5 min ;
  `FOR UPDATE SKIP LOCKED`, donc sûr à plusieurs instances). Un 404 n'est accepté qu'après 60 s (bien
  au-delà de 3 essais de 2 s). Une réservation déjà confirmée n'est pas « corrigée » à l'aveugle : statut
  `needs_review` + alerte critique. Métriques `saga_compensations_pending`,
  `saga_compensation_oldest_pending_seconds`, `saga_reconciliations_total{outcome}` ; alerte
  `SagaCompensationStuck` au-delà de 5 min. Démontré (`scripts/demo_reconciliation.py`) : Stock arrêté,
  commande annulée, réservation tardive → 2 pièces bloquées → **rendues en 15 s** par le job.
- **Paiement à l'issue incertaine** (traité le 08/12/2026). Avant : si le paiement réussissait mais que la
  réponse se perdait, la commande passait en échec et le stock était rendu alors que le client avait payé.
  Le client HTTP distingue maintenant « requête certainement pas partie » (circuit ouvert, connexion refusée :
  comportement inchangé, échec immédiat + stock rendu) et « requête partie, réponse perdue » (timeout de
  lecture, 5xx : `maybe_processed`). Dans le 2ᵉ cas, la commande reste **pending** (HTTP 202, motif
  `PAYMENT_UNCERTAIN`) **avec son stock réservé**, et le job de réconciliation relit le paiement par sa clé
  d'idempotence (`GET /v1/payments?idempotency_key=`, lecture seule, jamais d'encaissement) : payé → stock
  confirmé, `paid` ; refusé, ou absent après 60 s → stock rendu, `payment_failed`.
  Démontré (`scripts/demo_payment_uncertain.py`, Paiement relancé avec `PAYMENT_CHAOS_DELAY_S=3`) : commande
  payée mais réponse perdue → 202 pending → **paid en ~30 s**, un seul paiement en base ; commande refusée,
  réponse perdue → **payment_failed**, stock rendu.
  Limite restante : un paiement qui arriverait au service Paiement plus de 60 s après l'envoi serait encaissé
  sur une commande déjà en échec (remboursement à prévoir dans un vrai prestataire de paiement).
- **Saga interrompue après le paiement** (traité le 10/12/2026). Avant : si la confirmation du stock échouait ou si le
  service s'arrêtait en pleine Saga, une commande payée restait `pending` pour toujours. Maintenant l'échec est confié au
  job de réconciliation, qui reprend aussi toute commande `pending` depuis plus de 3 min. Le job batch
  `consistency-check` compare chaque nuit commandes, paiements et stock.
- ~~Les événements Kafka sont publiés après commit, sans outbox : si Kafka est arrêté, l'événement est perdu.~~
  **Résolu par l'outbox transactionnel (ADR-010)** : l'événement est écrit dans la transaction de la commande
  ou du mouvement de stock, puis publié par un relais ; Kafka arrêté ne fait plus perdre d'événement.

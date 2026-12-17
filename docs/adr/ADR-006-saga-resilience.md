# ADR-006 — Saga orchestrée, idempotence et résilience entre microservices

**Statut** : acceptée · **Volet** : 3 (plateforme & API) · **Date** : 15/11/2026, complétée le 11/12/2026
· Version détaillée (liens sans clé étrangère, incident 402010, réconciliation) : [details/](details/ADR-006-saga-resilience-details.md)

## Contexte
Une commande touche trois services qui ont chacun leur base : Commandes, Stock et Paiement. Il n'y a pas de
transaction commune. Un client peut renvoyer la même demande (double clic, réseau coupé). Un service peut tomber
sans entraîner les autres, et aucune clé étrangère ne relie `order_id` ou `product_id` d'un service à l'autre.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Saga orchestrée** (Commandes pilote) | Déroulé lisible à un seul endroit, compensation explicite, facile à démontrer | Le service Commandes connaît les autres |
| Saga chorégraphiée (événements Kafka) | Découplage fort | Flux difficile à suivre ; Kafka devient indispensable pour acheter |
| Transaction distribuée (2PC) | Atomicité stricte | Verrous longs, impossible entre PostgreSQL et MongoDB, fragile |

## Décision
**Saga orchestrée par le service Commandes** : prix relus dans le Catalogue → commande et lignes en **une**
transaction (`pending`) → réservation du stock (tout ou rien) → paiement → succès : stock confirmé, `paid` ; refus :
**compensation**, le stock est rendu et la commande passe en `payment_failed`.

- **Idempotence** : l'en-tête `Idempotency-Key` est obligatoire. La même clé renvoie la même commande et ne réserve
  qu'une fois ; la clé du paiement en est dérivée, donc un client n'est jamais débité deux fois.
- **Résilience** (`market_common/resilience.py`) : **timeout** de 2 s par défaut, **retry** avec attente croissante (seulement
  pour les appels idempotents), **circuit breaker** (3 échecs → ouvert 15 s → appel d'essai), **bulkhead**
  (10 appels simultanés au plus par service).
- **Liens sans clé étrangère** : le service qui possède un identifiant est le seul à pouvoir le faire exister
  ailleurs. Seul `orders-svc` réserve du stock ou crée un paiement, et un produit est vérifié par l'API Catalogue.
- **Issue incertaine** : si le paiement est parti mais que la réponse est perdue, la commande reste `pending`. Un job
  de réconciliation relit le paiement par sa clé, puis confirme ou rend le stock. Chaque demande de paiement a une
  échéance de 30 s, au-delà de laquelle le Paiement refuse sans rien écrire.

**CAP/BASE** : chaque service reste **exact** dans sa base (ACID), mais la commande entière est **cohérente à
terme** (BASE). Pendant quelques secondes, du stock peut être réservé pour une commande qui sera annulée.

## Conséquences
- Démontré (`scripts/demo_circuit_breaker.py`) : Paiement arrêté → 1re commande en 7 s (timeout et retry), puis
  circuit ouvert → échec en environ 70 ms. Le stock est rendu à chaque fois, et le circuit se referme au retour.
- Risque : une compensation peut échouer elle aussi. Elle est alors enregistrée dans `orders.saga_compensations` et
  rejouée toutes les 10 s, avec l'alerte `SagaCompensationStuck` au-delà de 5 min.
- Cas trouvé en test sous forte charge : un paiement enregistré après l'abandon de l'appel. Corrigé par l'échéance de
  paiement, et remboursé par `POST /v1/payments/{id}/refund`.
- **Plan B** : si le service Commandes devient un goulot, passer à une Saga chorégraphiée par Kafka. L'outbox
  (ADR-010) fournit déjà des événements fiables pour cela.

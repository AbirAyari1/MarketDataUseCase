# ADR-007 — Où le temps réel est justifié : arbitrage par rôle

**Statut** : acceptée · **Volets** : 4 (temps réel) et 2 (Lakehouse) · **Date** : 15/11/2026

## Contexte
Le streaming coûte plus cher que le batch : un processus Java permanent, des checkpoints, de la surveillance. Sur le
poste de démonstration, le job Spark occupe environ 1,7 Go de mémoire. Il doit servir là où l'attente se paie. Le
sujet demande de dire, rôle par rôle, si le temps réel est utile.

## Options
| Option | Pour | Contre |
|---|---|---|
| Tout en streaming | Une seule chaîne, tout est frais | Coûteux, et inutile pour le catalogue ou les analyses de fond |
| Tout en batch (J+1) | Simple, peu de mémoire | Rupture, fraude ou entrepôt plein découverts trop tard |
| **Mixte, décidé rôle par rôle** | Chaque besoin au juste coût | Deux chaînes à maintenir (streaming et batch) |

## Décision par rôle
| Rôle | Besoin | Adéquation | Ce qui est fait | Indicateurs suivis |
|---|---|---|---|---|
| service_account (paiement, fraude) | Fraude ou échecs de paiement avant la fin des achats | Très forte | Alerte par carte volée, et 3 refus en 5 min pour un même client | délai de détection, écart de comptage = 0 |
| logistics | Rupture d'une pièce unique, entrepôt au-delà de 90 % | Forte | `stock-events` partitionné par `warehouse_id`, alerte de saturation | fraîcheur, lag, alertes avant rupture |
| admin | Savoir qu'un service ou le flux est dégradé | Forte | Santé relevée toutes les 5 s, lag Kafka et durée des batchs dans Prometheus | lag < 1000, taux d'erreur |
| analyst | Ventes du jour, paniers abandonnés | Moyenne | Fenêtres de 1 min pré-agrégées, session de 2 min (démo) ou 30 min (production) | fraîcheur < 60 s, temps de réponse de l'API |
| catalog_manager | Voir un prix modifié | **Faible** | **Pas de streaming** : API GraphQL directe, effet immédiat | erreurs des mutations |

**CAP/BASE** : le streaming accepte d'être **cohérent à terme** (BASE). Un chiffre du jour peut avoir une à quelques
secondes de retard, mais il ne doit jamais compter deux fois le même événement (exactly-once, ADR-003). Les
décisions qui exigent l'exactitude (réserver, payer) restent dans les API et PostgreSQL.

## Conséquences
- Le catalogue reste hors du streaming, par choix : une API suffit, avec un effet en moins d'1 s.
- Les analyses de fond (ventes par catégorie et région, entonnoir) passent par le batch Lakehouse : moins cher,
  rejouable et versionné.
- Mesures sur le poste : alerte de paiement refusé en 0,9 s (médiane) et 2,0 s (p95), pour 2 s visées (ADR-003) ; environ
  250 événements en retard rattrapés en un seul batch après un redémarrage.
- Risque : sur une machine chargée, le streaming peut prendre du retard. Le lag est surveillé et alerte au-delà de
  1 000 messages.
- **Plan B** : si la mémoire manque, `start-all.ps1 -NoStreaming` coupe le streaming. Les tableaux s'appuient alors
  sur le batch. Pour descendre nettement sous la seconde, passer à Flink, ou au mode temps réel de Spark quand il gérera l'état (ADR-003).

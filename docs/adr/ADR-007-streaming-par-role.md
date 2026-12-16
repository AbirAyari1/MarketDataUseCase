# ADR-007 — Où le temps réel est justifié : arbitrage par rôle

**Statut** : acceptée · **Volets** : 2 et 4 · **Date** : 15/11/2026

## Contexte
Le streaming coûte plus cher que le batch (JVM permanente, checkpoints, surveillance). Sur le poste de
démonstration, le job Spark occupe ~1,7 Go de RAM. Il doit servir là où l'attente se paie.

## Décision par rôle
| Rôle | Besoin | Adéquation | Ce qui est fait | Indicateurs suivis |
|---|---|---|---|---|
| service_account (paiement, fraude) | Rafale d'échecs avant la fin des achats | Très forte | Alerte par paiement refusé + pic ≥ 5 échecs/min | délai de détection (`detection_delay_s`), écart de comptage = 0 (vérifié) |
| logistics | Rupture d'une pièce unique, entrepôt > 90 % | Forte | `stock-events` partitionné par `warehouse_id`, état par (produit, entrepôt), alerte saturation | fraîcheur, lag, alertes avant rupture |
| admin | Savoir qu'un service ou le flux est dégradé | Forte | Santé toutes les 5 s, lag Kafka et durée des batchs exposés en Prometheus | lag < 1000, taux d'erreur |
| analyst | Ventes du jour, paniers abandonnés | Moyenne | Fenêtres de 1 min pré-agrégées, session de 2 min (démo) / 30 min (prod) | fraîcheur < 60 s, réponse API |
| catalog_manager | Voir un prix modifié | **Faible** | **Pas de streaming** : API GraphQL synchrone, effet immédiat | erreurs des mutations |

## Conséquences
- Le catalogue n'est pas en streaming : c'est un choix, pas un oubli — une API suffit (effet < 1 s).
- Les analyses de fond (ventes par catégorie et région, entonnoir) passent par le **batch** Lakehouse :
  moins cher, rejouable, versionné.
- Mesures sur le poste : micro-batch 5 s, rattrapage d'un retard de ~250 événements en un batch après
  redémarrage. Pour descendre sous 2 s (paiement) : trigger continu ou Flink (ADR-003).

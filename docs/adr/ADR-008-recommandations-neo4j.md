# ADR-008 — Recommandations « achetés ensemble » : graphe Neo4j alimenté par l'API Commandes et Kafka

**Statut** : acceptée · **Volets** : 1 (NoSQL, bonus) et 4 (temps réel) · **Date** : 08/12/2026, révisée le 11/12/2026
· Version détaillée (cohérence, RGPD, révision) : [details/](details/ADR-008-recommandations-neo4j-details.md)

## Contexte
La fiche produit doit proposer « Les clients qui ont acheté ceci ont aussi acheté… ». C'est une question de
**relations** : quels produits sont reliés à celui-ci, et avec quelle force. Contraintes : Windows sans Docker,
environ 16 Go de mémoire dont 2 Go déjà pris par Spark, et un DPO qui doit pouvoir valider sans réserve.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Graphe Neo4j** | Les relations sont la donnée ; une extension (région, artisan, 2 sauts) n'est qu'un motif de plus | Une base et un processus Java de plus |
| Auto-jointure SQL à chaque affichage | Rien à installer | Mesuré : 368 ms par fiche contre 10 ms avec le graphe, et charge sur la base des commandes |
| Table de paires dans PostgreSQL | Simple pour « achetés ensemble » seul | Chaque extension devient une requête récursive |
| Job Spark (FP-Growth) | Algorithme standard | Une 2ᵉ application Spark, que la mémoire du poste ne permet pas |

## Décision
- **Neo4j 5.26 LTS Community**, mémoire Java limitée à 256 Mo, écoute locale uniquement. Un **service Recommandations**
  (port 8007) sur le même socle que les autres.
- **Graphe** : `(:Product)-[:BOUGHT_WITH {orders, weight}]->(:Product)`. **Aucun client dans le graphe.**
- **Score** : similarité cosinus pondérée par l'ancienneté (demi-vie de 7 jours), pour que les produits populaires
  ne soient pas recommandés partout. Une paire n'est proposée qu'à partir de 3 commandes communes.
- **Alimentation** : chargement complet **par l'API du service Commandes** (`GET /v1/purchases/snapshot`, compte
  `reco-svc`), en environ 6,5 s pour 200 000 commandes ; puis le flux Kafka `order_paid` met le graphe à jour en
  moins d'1 s.

**CAP/BASE** : les recommandations sont **cohérentes à terme** (BASE). Une suggestion légèrement en retard ne gêne
personne, alors qu'une boutique qui ne s'affiche plus gênerait. On choisit donc la **disponibilité**.

## Conséquences
- Ni oubli ni double comptage entre chargement et flux : la photo des achats porte une heure, et le flux ignore les
  commandes payées avant.
- RGPD : ni client, ni email, ni montant dans Neo4j. Le droit à l'effacement n'y a rien à effacer.
- Neo4j en panne : circuit breaker et réponse 503. La fiche produit s'affiche sans le bloc, et le flux reprend au
  retour de Neo4j.
- Coût : 377 Mo mesurés pour tout le processus Neo4j.
- **Plan B** : si la mémoire manque, arrêter Neo4j. La boutique fonctionne sans recommandations. Le rechargement de
  nuit (ADR-009) corrige toute dérive du flux.

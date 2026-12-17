# Test de charge — 17/12/2026 19:07

Poste : Windows 11, 16 processeurs logiques, environ 16 Go de mémoire, sur secteur, avec toute la plateforme lancée à côté. Script : `tests/load/load_test.py`.

**Résultat : intégrité conservée sous charge, aucune anomalie.**

La partie A tourne sur une **copie jetable** de la base (204 066 commandes), supprimée à la fin.

## A0. Connexion neuve ou connexion gardée ouverte

| Étape | Temps médian |
|---|---|
| Ouvrir une connexion | 53 ms |
| Première requête de cette connexion (PostgreSQL charge la description des partitions) | 73 ms |
| Même requête ensuite | 0,4 ms |

D'où le **pool de connexions** de chaque service. Les mesures suivantes portent sur des connexions déjà ouvertes.

## A1. Survente : 400 acheteurs pour 100 pièces

400 demandes d'une pièce du même produit, 32 en parallèle, par le vrai code du service Stock (`InventoryService.reserve`, verrou `FOR UPDATE`).

| Mesure | Attendu | Obtenu |
|---|---|---|
| Réservations acceptées | 100 | 100 |
| Refus « stock insuffisant » | 300 avec la ligne suivante | 300 |
| Refus faute de connexion libre en 5 s (rien d'écrit) | — | 0 |
| Autres erreurs | 0 | 0 |
| Stock restant | 0 | 0 |
| Pièces réservées en base | 100 | 100 |
| Durée totale | — | 0,75 s |
| Temps par demande, p50 / p95 | — | 18 / 198 ms |

**Aucune survente.**

## A2. Charge mixte sur PostgreSQL

`pgbench`, 40 s par palier, 80 % de lectures (les requêtes de la page Commandes) et 20 % de créations de commande avec deux lignes.

Les premières secondes, où les connexions s'ouvrent, ne sont pas comptées.

| Clients simultanés | Transactions | Transactions/s | p50 | p95 | p99 | Échecs |
|---|---|---|---|---|---|---|
| 1 | 3 018 | 76 | 14,0 ms | 25,0 ms | 33,9 ms | 0 |
| 8 | 9 358 | 252 | 31,8 ms | 59,3 ms | 88,6 ms | 0 |
| 16 | 8 162 | 250 | 54,3 ms | 148,7 ms | 292,1 ms | 0 |
| 32 | 3 276 | 198 | 107,1 ms | 564,6 ms | 907,6 ms | 0 |

## A3. Intégrité après la charge

4 972 commandes créées pendant le test.

| Contrôle | Anomalies |
|---|---|
| Commande dont le total diffère de ses lignes (commandes du test) | 0 |
| Commande du test sans ses deux lignes | 0 |
| Ligne sans commande | 0 |
| Stock négatif ou réservé supérieur au stock | 0 |
| Commande dans la partition par défaut | 0 |

## B1. Temps de réponse des API (lecture seule)

Appels directs aux services, car la gateway limite volontairement chaque adresse à 30 requêtes/s. 10 s par palier, après une mise en route non mesurée ; une seule instance par service, client et serveur sur la même machine. Aux paliers de 30 et 60 clients, le poste est saturé, car il porte à la fois les clients, les services et les bases : ces paliers cherchent le plafond.

| API | Clients | Requêtes/s | p50 | p95 | p99 | Erreurs |
|---|---|---|---|---|---|---|
| Commandes `GET /v1/orders` | 1 | 2 | 649 ms | 782 ms | 782 ms | 0 |
| Commandes `GET /v1/orders` | 10 | 54 | 60 ms | 569 ms | 2 644 ms | 0 |
| Commandes `GET /v1/orders` | 30 | 35 | 417 ms | 753 ms | 7 780 ms | 0 |
| Commandes `GET /v1/orders` | 60 | 41 | 790 ms | 3 198 ms | 7 592 ms | 0 |
| Catalogue GraphQL `products` | 1 | 55 | 16 ms | 23 ms | 77 ms | 0 |
| Catalogue GraphQL `products` | 10 | 62 | 145 ms | 287 ms | 316 ms | 0 |
| Catalogue GraphQL `products` | 30 | 72 | 420 ms | 597 ms | 685 ms | 0 |
| Catalogue GraphQL `products` | 60 | 77 | 748 ms | 1 033 ms | 1 735 ms | 0 |
| Stock `GET /v1/warehouses` | 1 | 100 | 9 ms | 14 ms | 55 ms | 0 |
| Stock `GET /v1/warehouses` | 10 | 111 | 73 ms | 164 ms | 498 ms | 0 |
| Stock `GET /v1/warehouses` | 30 | 96 | 304 ms | 463 ms | 549 ms | 0 |
| Stock `GET /v1/warehouses` | 60 | 99 | 558 ms | 942 ms | 1 220 ms | 0 |

## B2. Quota de la gateway

300 appels envoyés d'un coup depuis la même adresse (quota : 30/s, réserve de 60).

| Réponse | Nombre |
|---|---|
| 200 | 86 |
| 429 | 214 |

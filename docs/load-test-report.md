# Test de charge — 17/12/2026 21:31

Poste : Windows 11, 16 processeurs logiques, environ 16 Go de mémoire, sur secteur, avec toute la plateforme lancée à côté. Script : `tests/load/load_test.py`.

**Résultat : intégrité conservée sous charge, aucune anomalie.**

La partie A tourne sur une **copie jetable** de la base (204 132 commandes), supprimée à la fin.

## A0. Connexion neuve ou connexion gardée ouverte

| Étape | Temps médian |
|---|---|
| Ouvrir une connexion | 451 ms |
| Première requête de cette connexion (PostgreSQL charge la description des partitions) | 592 ms |
| Même requête ensuite | 0,6 ms |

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
| Durée totale | — | 2,29 s |
| Temps par demande, p50 / p95 | — | 16 / 1 674 ms |

**Aucune survente.**

## A2. Charge mixte sur PostgreSQL

`pgbench`, 40 s par palier, 80 % de lectures (les requêtes de la page Commandes) et 20 % de créations de commande avec deux lignes.

Les premières secondes, où les connexions s'ouvrent, ne sont pas comptées.

| Clients simultanés | Transactions | Transactions/s | p50 | p95 | p99 | Échecs |
|---|---|---|---|---|---|---|
| 1 | 2 398 | 61 | 17,9 ms | 26,9 ms | 32,6 ms | 0 |
| 8 | 9 214 | 252 | 32,5 ms | 57,1 ms | 83,1 ms | 0 |
| 16 | 7 710 | 240 | 61,3 ms | 130,1 ms | 289,5 ms | 0 |
| 32 | 5 458 | 220 | 96,9 ms | 459,8 ms | 1 042,8 ms | 0 |

## A3. Intégrité après la charge

5 153 commandes créées pendant le test.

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
| Commandes `GET /v1/orders` | 1 | 37 | 24 ms | 41 ms | 117 ms | 0 |
| Commandes `GET /v1/orders` | 10 | 80 | 109 ms | 238 ms | 262 ms | 0 |
| Commandes `GET /v1/orders` | 30 | 58 | 492 ms | 868 ms | 1 055 ms | 0 |
| Commandes `GET /v1/orders` | 60 | 69 | 761 ms | 1 362 ms | 1 815 ms | 0 |
| Catalogue GraphQL `products` | 1 | 47 | 19 ms | 29 ms | 76 ms | 0 |
| Catalogue GraphQL `products` | 10 | 52 | 179 ms | 310 ms | 397 ms | 0 |
| Catalogue GraphQL `products` | 30 | 51 | 570 ms | 813 ms | 878 ms | 0 |
| Catalogue GraphQL `products` | 60 | 83 | 706 ms | 864 ms | 1 642 ms | 0 |
| Stock `GET /v1/warehouses` | 1 | 133 | 6 ms | 11 ms | 54 ms | 0 |
| Stock `GET /v1/warehouses` | 10 | 105 | 74 ms | 174 ms | 229 ms | 0 |
| Stock `GET /v1/warehouses` | 30 | 99 | 258 ms | 457 ms | 2 248 ms | 0 |
| Stock `GET /v1/warehouses` | 60 | 101 | 569 ms | 874 ms | 1 248 ms | 0 |

## B2. Quota de la gateway

300 appels envoyés d'un coup depuis la même adresse (quota : 30/s, réserve de 60).

| Réponse | Nombre |
|---|---|
| 200 | 86 |
| 429 | 214 |


# ADR-011 — Suivi de navigation de la boutique (clickstream réel)

**Statut** : acceptée · **Volets** : 3 (plateforme) et 4 (temps réel) · **Date** : 16/12/2026
· Version détaillée (RGPD, sessions, limites) : [details/](details/ADR-011-suivi-navigation-boutique-details.md)

## Contexte
Le topic `clickstream-events` n'était alimenté que par le simulateur. La vraie boutique Angular ne signalait rien :
un panier rempli à la main n'était jamais détecté comme **abandonné**, et l'entonnoir du Lakehouse ne mesurait que
des visiteurs simulés.

## Options
| Option | Pour | Contre |
|---|---|---|
| Garder le simulateur seul | Rien à faire | Les alertes ne réagissent pas à la vraie boutique |
| Un service de collecte dédié | Responsabilité isolée | Un 9ᵉ processus à lancer, surveiller et sécuriser |
| Outil d'analyse externe | Tableaux tout faits | Données hors de la plateforme, et consentement à gérer |
| **Route du service Catalogue** | Il connaît les produits, et donc les prix réels | Le Catalogue porte une route de plus |

## Décision
- **Route publique `POST /v1/events/clicks`** (contrat `clickstream.v1.yaml`), servie par le Catalogue, qui publie
  dans `clickstream-events` avec `session_id` comme clé.
- **Rien n'est cru sur parole** : le Catalogue complète l'événement avec la catégorie et le prix lus dans MongoDB,
  refuse un produit inconnu (404) ou un champ en trop (400), et date l'événement avec l'heure du serveur.
- **Gateway** : POST seul, limite de 5 événements par seconde et par adresse IP.
- **Interface** : vue de page, recherche, vue produit, ajout et retrait du panier, début de commande, achat.
- **Livraison au mieux**, sans outbox : un clic perdu fausse une statistique, pas une commande, et la boutique ne
  dépend jamais du suivi.

**CAP/BASE** : le suivi choisit la **disponibilité** (BASE). Si Kafka est arrêté, des clics sont perdus, mais la
boutique continue de vendre.

## Conséquences
- Un panier rempli à la main est signalé comme abandonné environ 2 min 30 après le dernier clic (démo : session de
  2 min ; production : 30 min).
- RGPD : aucun jeton, aucun `customer_id`, et un identifiant de visite tiré au hasard. L'équipe interne n'est pas
  suivie. Étape suivante avant une mise en production : un bandeau de consentement.
- Risque : Spark ne ferme une session que lorsque d'autres événements arrivent (temps de l'événement). Seul sur le
  site, il faut un second visiteur ou le simulateur.
- **Plan B** : si le volume grandit, sortir la route dans un service de collecte dédié ; le contrat et le topic ne
  changent pas.

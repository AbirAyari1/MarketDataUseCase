# ADR-005 — API gateway NGINX, JWT et contrôle d'accès par rôle (RBAC)

> Version détaillée de l'ADR-005 (historique, mesures, incidents). La fiche d'une page est dans le dossier parent.

**Statut** : acceptée · **Volet** : 3 (plateforme & API) · **Date** : 15/11/2026

## Contexte
Une seule porte d'entrée pour l'interface et les équipes internes ; savoir **qui** appelle (401) et ce
qu'il a **le droit** de faire (403) ; limiter les abus (brute force, rafales). Le port 8080 est déjà pris
sur le poste ; pas de Docker.

## Options
| Option | Pour | Contre |
|---|---|---|
| **NGINX** | Binaire Windows officiel, `auth_request`, `limit_req`, très léger | Vérification JWT déléguée (pas de module JWT natif en open source) |
| Kong | Plugins JWT, rate limiting, admin API | Nécessite une base et en pratique Docker |
| Traefik | Configuration dynamique | Middleware JWT payant ou externe |

## Décision
**NGINX 1.30 sur le port 8090.**
- Authentification **à la gateway** : chaque appel `/api/v1/*` déclenche une sous-requête `auth_request`
  vers `GET /v1/auth/verify` (signature + expiration du JWT) → 401 au format JSON commun sinon.
- Autorisation **dans chaque service** : dépendance réutilisable `require_roles("analyst", "admin")`
  (REST) et contrôle dans **chaque** résolveur GraphQL. Refus par défaut, chaque refus est journalisé.
- JWT HS256 de **15 minutes** (claims `sub`, `roles`, `exp` — jamais d'email), jeton de renouvellement de 8 h ;
  mots de passe **bcrypt** ; comptes techniques par **clé d'API** (`<compte>.<secret>`, hachée) échangée contre
  un JWT court (`service_account`).
- Limitation : 30 req/s par IP sur l'API, **10 req/min** sur la connexion (6e tentative rapide → 429).
- 6 rôles : les 5 du sujet (`admin`, `catalog_manager`, `analyst`, `logistics`, `service_account`) et
  `customer` (précision du sujet du 06/12/2026, voir ci-dessous).

## Complément — rôle `customer` (06/12/2026)
Précision du sujet : l'équipe interne se connecte dès le début (sans jeton valide → 401 à la gateway) ;
les clients consultent le site et le catalogue **sans compte** et ne s'identifient que pour **commander**.

| Rôle `customer` | Comment c'est garanti |
|---|---|
| Lire le catalogue | Route `/api/v1/graphql` publique à la gateway (`auth_request` vers `verify?optional=true` : sans jeton → passe, jeton faux → 401). Les résolveurs de lecture ne montrent que les produits actifs hors équipe interne ; les mutations restent `admin`/`catalog_manager` (FORBIDDEN). |
| Créer une commande | `POST /v1/orders` accepte `customer`. Le client est **déduit du JWT** (`orders.customers.user_id` = `sub`) ; un `customer_id` étranger → 403 ; sans fiche → 409 `PROFILE_REQUIRED`. |
| Lire uniquement ses commandes | `GET /v1/orders` filtré côté serveur ; `GET /v1/orders/{id}` d'un autre client → **404** (on ne révèle pas son existence). Une `Idempotency-Key` d'un autre client → 409 (sinon la relecture renverrait sa commande). |

- Même mécanisme que les autres : login → JWT, 401 à la gateway, 403 dans chaque service.
- Compte client créé par `POST /v1/auth/register` (public, limité à 10/min comme le login). Le rôle est
  **imposé** côté serveur (`customer`), jamais lu dans la requête ; `customer` ne se combine pas avec un rôle interne.
- RGPD : l'email du client reste dans `auth.users` ; la fiche `orders.customers` ne garde que nom, ville, pays
  et `user_id`. Dans le Data Lake, la clé client est le SHA-256 salé de l'email, ou de `user:<id>` sans email.
- Lien compte ↔ fiche sans clé étrangère entre schémas (même principe que `product_id`), contrainte d'unicité.

## Conséquences
- Double contrôle volontaire : un service appelé directement (hors gateway) refuse aussi un jeton absent.
- HS256 implique un secret partagé par les services ; en production : RS256 (clé privée seulement dans Auth).
- Pas de révocation immédiate d'un JWT : durée courte (15 min) et rôles relus au renouvellement.
- Tests : sans jeton 401, jeton invalide 401, analyst `POST /v1/orders` 403, même appel en admin 201,
  catalogue anonyme 200, client : sa commande 201, commande d'un autre 404, routes internes 403
  (`tests/e2e`). Plan B : Kong si la plateforme passe sur Kubernetes.

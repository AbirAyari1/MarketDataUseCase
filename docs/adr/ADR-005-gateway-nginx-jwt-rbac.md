# ADR-005 — API gateway NGINX, JWT et contrôle d'accès par rôle (RBAC)

**Statut** : acceptée · **Volet** : 3 (plateforme & API) · **Date** : 15/11/2026
· Version détaillée (rôle `customer`) : [details/](details/ADR-005-gateway-nginx-jwt-rbac-details.md)

## Contexte
Il faut une seule porte d'entrée pour l'interface et les équipes internes, savoir **qui** appelle (sinon 401) et ce
qu'il a **le droit** de faire (sinon 403), et limiter les abus (essais de mots de passe, rafales d'appels).
Contraintes : le port 8080 est déjà pris sur le poste, et il n'y a pas de Docker.

## Options
| Option | Pour | Contre |
|---|---|---|
| **NGINX** | Binaire Windows officiel, `auth_request`, `limit_req`, très léger | Vérification du JWT déléguée (pas de module JWT natif en open source) |
| Kong | Plugins JWT et limitation, API d'administration | Demande une base et, en pratique, Docker |
| Traefik | Configuration dynamique | Contrôle JWT payant ou externe |

## Décision
**NGINX 1.30 sur le port 8090.**
- **Authentification à la gateway** : chaque appel protégé passe d'abord par `GET /v1/auth/verify` (signature et
  expiration du JWT). Sinon, 401 au format JSON commun. Seules routes publiques : connexion, inscription, lecture du
  catalogue, photos, recommandations et clics ; un jeton faux y est aussi refusé.
- **Autorisation dans chaque service** : dépendance réutilisable `require_roles("analyst", "admin")` en REST, et
  contrôle dans chaque résolveur GraphQL. Refus par défaut, chaque refus est écrit dans les logs.
- **JWT HS256 de 15 min**, avec `sub`, `roles` et `exp`, jamais d'email. Jeton de renouvellement de 8 h.
  Mots de passe hachés avec **bcrypt**.
- **Comptes techniques** : une clé d'API hachée, échangée contre un JWT court du rôle `service_account`.
  Certaines routes n'acceptent qu'un service nommé (par exemple, seul `orders-svc` réserve du stock).
- **Limitation** : 30 requêtes/s par adresse IP sur l'API, et 10 par minute sur la connexion (429 au-delà).
- **Rôles** : les 5 du sujet, plus `customer` pour les clients de la boutique. `customer` ne se cumule pas avec
  un rôle interne, et un client ne voit que ses propres commandes.

**CAP/BASE** : la sécurité choisit l'**exactitude**. Si le service Auth est arrêté, la gateway refuse l'appel plutôt
que de le laisser passer sans vérification.

## Conséquences
- Double contrôle voulu : un service appelé directement, sans passer par la gateway, refuse aussi un jeton absent.
- Risque : HS256 impose un secret partagé par les services. En production, on passerait à RS256, avec la clé privée
  seulement dans Auth.
- Un droit retiré s'applique en 15 min au plus : durée courte du JWT, et rôles relus à chaque renouvellement.
- Testé (`tests/e2e`) : sans jeton 401, jeton invalide 401, `analyst` qui fait `POST /v1/orders` 403, même appel
  en `admin` 201, catalogue anonyme 200, commande d'un autre client 404.
- **Plan B** : Kong ou Traefik si la plateforme passe sur Kubernetes. Les services ne changent pas, car leur
  contrôle des rôles ne dépend pas de la gateway.

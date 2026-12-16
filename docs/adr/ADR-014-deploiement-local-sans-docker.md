# ADR-014 — Déploiement local sans Docker : une commande, des scripts PowerShell

**Statut** : acceptée · **Volet** : 3 (plateforme & API — déploiement) · **Date** : 16/12/2026

## Contexte
Le sujet suggère des services conteneurisés lancés avec docker-compose. La plateforme compte une vingtaine de
processus : 8 services FastAPI, la gateway NGINX, PostgreSQL, MongoDB, Kafka, Spark (streaming et batch), le stockage
S3 SeaweedFS, Neo4j, Prometheus, Grafana et Jaeger. Contraintes du poste de démonstration : Windows 11, environ
16 Go de mémoire, dont près de 2 Go pour le seul job Spark ; projet à faire tourner **en local, sans Docker** ; le
port 8080 est déjà pris. Le sujet accepte une simplification si elle est justifiée.

## Options
| Option | Pour | Contre |
|---|---|---|
| docker-compose (Docker Desktop, WSL2) | Standard, reproductible sur toute machine | Hors des contraintes du projet ; la machine virtuelle WSL2 réserve sa propre mémoire en plus des processus |
| Kubernetes local (kind, minikube) | Proche de la production | Encore plus lourd ; rien de ce qu'il apporte n'est utile à un seul poste |
| **Exécutables natifs + scripts PowerShell** | Mémoire au plus juste, binaires Windows officiels, une seule commande | Moins portable : documenté pour Windows uniquement |

## Décision
- **Une commande** : `powershell -ExecutionPolicy Bypass -File start-all.ps1` lance tout dans l'ordre et vérifie que
  chaque service répond sur `/health`. `stop-all.ps1` arrête tout. Options : `-NoStreaming` et `-NoBatch`.
- **Un script par brique** dans `scripts/` (`start-kafka.ps1`, `start-s3.ps1`, `start-gateway.ps1`,
  `start-services.ps1`, `start-monitoring.ps1`…), qui peut aussi se relancer seul pendant une démonstration.
- **Configuration versionnée** comme le serait un docker-compose : `gateway/nginx.conf`, `platform/` (Kafka,
  Prometheus, Grafana, Jaeger, Neo4j, jobs batch), migrations SQL rejouables (`db/migrate.py`).
- **Isolation sans conteneur** : un schéma et un rôle PostgreSQL par service, une écoute en `127.0.0.1` seulement,
  des secrets dans `.env` (hors du dépôt), un journal par service dans `logs/`.

**CAP/BASE** : sans objet pour ce choix. Il ne touche pas à la donnée, seulement à la façon de lancer les processus.

## Conséquences
- La démonstration démarre en une commande sur le poste, avec plus de mémoire disponible pour Spark et Neo4j.
- Risque : l'installation demande d'avoir les outils du README (Java 17, PostgreSQL 18, MongoDB, Python, Node). Le
  README les liste avec leur version, une seule fois.
- Pas de limite de mémoire ou de CPU par service, alors qu'un conteneur en aurait. Le bulkhead et les circuit
  breakers (ADR-006) limitent l'effet d'une panne d'un service sur les autres.
- Chaque service est déjà prêt pour un conteneur : un processus, une configuration par variables d'environnement,
  une sonde `/health`, et ses données dans les bases ou le stockage S3, pas sur son disque.
- **Plan B** : sur Linux ou dans le cloud, un `Dockerfile` par service (même image Python, seul le dossier change) et
  un docker-compose pour PostgreSQL, MongoDB, Kafka, MinIO, Prometheus, Grafana et Jaeger. Le code ne change pas,
  seules les adresses dans `.env` changent.

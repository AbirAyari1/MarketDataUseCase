# ADR-013 — Traces distribuées OpenTelemetry, affichées dans Jaeger

**Statut** : acceptée · **Volet** : 3 (plateforme & API — observabilité) · **Date** : 16/12/2026

## Contexte
Le sujet demande des traces OpenTelemetry en plus des métriques et des logs. Une commande traverse la gateway, le
service Commandes, le Stock et le Paiement. Quand elle est lente ou échoue, les métriques disent *qu'il* y a un
problème, pas *où*. Jusqu'ici, seul un identifiant de requête maison (`X-Request-Id`) reliait les logs.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Jaeger v2** (un exécutable) | Interface de traces complète, reçoit l'OTLP directement, binaire Windows officiel | Stockage en mémoire dans notre configuration |
| Grafana Tempo | S'intègre à Grafana | Pas de binaire Windows officiel ; il faut Grafana pour voir quoi que ce soit |
| Collecteur OpenTelemetry + Jaeger | Architecture de référence (filtrage, échantillonnage) | Un processus de plus, inutile à cette échelle |
| Traces dans les logs seulement | Rien à installer | Aucune vue d'ensemble d'une requête : on reconstitue à la main |

## Décision
- **SDK OpenTelemetry** dans la bibliothèque commune (`market_common.observability`), donc dans les 8 services :
  - requêtes reçues : **traçage natif de FastAPI** (0.163), sauf `/health` et `/metrics` ;
  - appels entre services : instrumentation **httpx**, qui ajoute l'en-tête W3C `traceparent` ;
  - **SQL** (texte de la requête seul, jamais les valeurs : pas de donnée personnelle) et **MongoDB**.
- **Export OTLP HTTP** par lots vers **Jaeger v2** (`127.0.0.1:4318`), interface sur http://127.0.0.1:16686, écoute
  locale uniquement (`platform/jaeger/config.yaml`), lancé par `scripts/start-monitoring.ps1`.
- **Un seul identifiant partout** : l'identifiant tiré par la gateway NGINX (32 caractères hexadécimaux) devient
  l'identifiant de la trace. Le même `trace_id` se lit dans le log NGINX, les logs JSON, le corps des erreurs et
  Jaeger.

**CAP/BASE** : l'observabilité choisit la **disponibilité** du service observé. L'export des traces est
asynchrone : si Jaeger est arrêté, des traces sont perdues, mais aucune requête n'est ralentie ni refusée.

## Conséquences
- Une trace réelle montre où passe le temps : sur une lecture de produit de 476 ms, 397 ms servent à obtenir le
  jeton de service et 10 à 18 ms au SQL.
- Stockage en mémoire, vidé au redémarrage de Jaeger : suffisant pour diagnostiquer. L'historique demande le plan B.
- Les traces couvrent tout le parcours HTTP, de la gateway aux bases. Étape suivante : transporter le contexte dans les
  en-têtes Kafka, pour suivre l'événement jusqu'à Spark.
- `OTEL_SDK_DISABLED=true` coupe les traces sans toucher au code, et `OTEL_EXPORTER_OTLP_ENDPOINT` change la
  destination.
- **Plan B** : en production, un collecteur OpenTelemetry avec échantillonnage, et un stockage durable pour Jaeger
  (Elasticsearch, Cassandra ou ClickHouse). Les services ne changent pas : seule l'adresse d'export change.

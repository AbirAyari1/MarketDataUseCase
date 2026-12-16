# ADR-013 — Traces distribuées OpenTelemetry, affichées dans Jaeger

**Statut** : acceptée · **Volet** : 4 (observabilité) · **Date** : 16/12/2026

## Contexte
Le sujet demande des traces OpenTelemetry en plus des métriques et des logs. Une commande traverse la gateway, le
service Commandes, le Stock et le Paiement : quand elle est lente ou échoue, les métriques disent *qu'il* y a un
problème, pas *où*. Jusqu'ici, seul un identifiant de requête maison (`X-Request-Id`) reliait les logs.

## Options
| Option | Pour | Contre |
|---|---|---|
| **Jaeger v2** (un exécutable) | Interface de traces complète, reçoit l'OTLP directement, binaire Windows officiel | Stockage en mémoire dans notre configuration |
| Grafana Tempo | S'intègre à Grafana | Pas de binaire Windows officiel ; à coupler à Grafana pour voir quoi que ce soit |
| Collecteur OpenTelemetry + Jaeger | Architecture de référence (filtrage, échantillonnage) | Un processus de plus, inutile à cette échelle |
| Traces dans les logs seulement | Rien à installer | Aucune vue d'ensemble d'une requête : on reconstitue à la main |

## Décision
- **SDK OpenTelemetry** dans la bibliothèque commune (`market_common.observability`), donc dans les 8 services :
  - requête reçue : **traçage natif de FastAPI** (0.163), actif dès que le fournisseur de traces est défini ;
    `/health` et `/metrics` exclus (sondes toutes les 5 s) ;
  - appels entre services : instrumentation **httpx**, qui ajoute l'en-tête W3C `traceparent` ;
  - **SQL** (une étape par requête, texte seul, jamais les valeurs : pas de donnée personnelle dans les traces) et
    **MongoDB** (catalogue).
- **Export OTLP HTTP** par lots vers **Jaeger v2** (`127.0.0.1:4318`), interface sur http://127.0.0.1:16686, écoute
  locale uniquement (`platform/jaeger/config.yaml`), lancé par `scripts/start-monitoring.ps1`.
- **Un seul identifiant partout** : la gateway NGINX tire déjà un `$request_id` de 32 caractères hexadécimaux, le format
  d'un identifiant de trace. Le service qui reçoit la requête le reprend comme identifiant de trace : le même
  `trace_id` se lit dans le log de la gateway, les logs JSON des services, le corps des erreurs (`{"trace_id"}`) et
  Jaeger. On copie l'identifiant d'une erreur et on retrouve toute la requête dans Jaeger.

## Conséquences
- Jaeger arrêté : rien ne bloque (export asynchrone, délai de 2 s), les traces de cette période sont perdues.
- Stockage en mémoire, perdu au redémarrage de Jaeger : suffisant pour diagnostiquer ; en production, Elasticsearch,
  Cassandra ou ClickHouse, et un collecteur avec échantillonnage (on ne garde pas 100 % des traces).
- Les traces s'arrêtent à Kafka : le contexte n'est pas encore transporté dans les événements (en-têtes Kafka) jusqu'au
  job Spark. Suite prévue.
- `OTEL_SDK_DISABLED=true` coupe les traces sans toucher au code ; `OTEL_EXPORTER_OTLP_ENDPOINT` change la destination.

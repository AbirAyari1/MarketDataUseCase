"""Surveillance du flux : métriques Prometheus exposées par le job Spark (http://127.0.0.1:8010/metrics).

Alimentées par un StreamingQueryListener à chaque micro-batch :
- débit en entrée et en traitement (messages/s), et messages lus au total (stream_input_rows_total)
- retard de lecture Kafka (lag, en messages) — fourni par la source Kafka de Spark
- durée des micro-batchs, lignes d'état, erreurs
"""
from __future__ import annotations

import json
import logging

from prometheus_client import Counter, Gauge, start_http_server
from pyspark.sql.streaming import StreamingQueryListener

log = logging.getLogger("streaming.monitoring")

INPUT_RATE = Gauge("stream_input_rows_per_second", "Messages lus par seconde", ["query"])
PROCESS_RATE = Gauge("stream_processed_rows_per_second", "Messages traités par seconde", ["query"])
BATCH_DURATION = Gauge("stream_batch_duration_ms", "Durée du dernier micro-batch", ["query"])
LAG = Gauge("stream_kafka_lag_messages", "Retard de lecture Kafka (max des partitions)", ["query", "topic"])
STATE_ROWS = Gauge("stream_state_rows", "Lignes d'état conservées (fenêtres, dédoublonnage)", ["query"])
BATCHES = Counter("stream_batches_total", "Micro-batchs terminés", ["query"])
# Compteur (et non jauge) : rate() donne le vrai débit, y compris 0 quand Kafka ne reçoit plus rien.
INPUT_ROWS = Counter("stream_input_rows", "Messages lus dans Kafka", ["query"])
ERRORS = Counter("stream_query_errors_total", "Requêtes de streaming arrêtées sur erreur", ["query"])
LAST_BATCH_TS = Gauge("stream_last_batch_timestamp_seconds", "Horodatage du dernier micro-batch", ["query"])


class PrometheusListener(StreamingQueryListener):
    def onQueryStarted(self, event):
        log.info("requête démarrée : %s", event.name)

    def onQueryProgress(self, event):
        p = event.progress
        name = p.name or str(p.id)
        INPUT_RATE.labels(name).set(p.inputRowsPerSecond or 0)
        PROCESS_RATE.labels(name).set(p.processedRowsPerSecond or 0)
        BATCH_DURATION.labels(name).set((p.durationMs or {}).get("triggerExecution", 0))
        STATE_ROWS.labels(name).set(sum(op.numRowsTotal for op in (p.stateOperators or [])))
        BATCHES.labels(name).inc()
        INPUT_ROWS.labels(name).inc(p.numInputRows or 0)
        import time  # noqa: PLC0415

        LAST_BATCH_TS.labels(name).set(time.time())
        for source in p.sources or []:
            metrics = source.metrics or {}
            if "maxOffsetsBehindLatest" in metrics:
                topic = source.description.split("[")[-1].rstrip("]]").split("]")[0] if "[" in source.description else "?"
                LAG.labels(name, topic).set(float(metrics["maxOffsetsBehindLatest"]))

    def onQueryIdle(self, event):
        pass

    def onQueryTerminated(self, event):
        if event.exception:
            ERRORS.labels(str(event.id)).inc()
            log.error("requête arrêtée sur erreur : %s", event.exception[:500])


def start(spark, port: int = 8010) -> None:
    start_http_server(port, addr="127.0.0.1")
    spark.streams.addListener(PrometheusListener())
    log.info("métriques du flux sur http://127.0.0.1:%s/metrics", port)

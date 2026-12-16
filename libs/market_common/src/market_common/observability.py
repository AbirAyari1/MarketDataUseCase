"""Logs JSON lisibles, métriques Prometheus, traces OpenTelemetry, /health et /metrics pour chaque service.

Traces (OpenTelemetry → Jaeger, http://127.0.0.1:16686) :
  - une trace par requête HTTP reçue (traçage natif de FastAPI, actif dès que setup_tracing définit le
    fournisseur), avec les appels sortants vers les autres services (httpx),
    les requêtes SQL (PostgreSQL) et les commandes MongoDB comme étapes (spans) de cette trace ;
  - le contexte passe d'un service à l'autre par l'en-tête W3C « traceparent » (ajouté par httpx) ;
  - l'identifiant de trace est celui de la gateway NGINX ($request_id, 32 caractères hexadécimaux, envoyé en
    X-Request-Id) : le même identifiant se retrouve dans le log de la gateway, les logs JSON des services,
    le corps des erreurs ({"trace_id"}) et Jaeger.
Variables (standard OpenTelemetry) : OTEL_SDK_DISABLED=true coupe les traces ; OTEL_EXPORTER_OTLP_ENDPOINT
change la destination (défaut http://127.0.0.1:4318, Jaeger local).
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response
from opentelemetry import trace
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "http_requests_total", "Requêtes HTTP reçues", ["service", "method", "route", "status"]
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "Temps de réponse HTTP",
    ["service", "method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
SERVICE_UP = Gauge("service_up", "1 si le service répond", ["service"])

_STD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload.update({k: v for k, v in record.__dict__.items() if k not in _STD_ATTRS})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(service: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for noisy in ("uvicorn.access", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ------------------------------------------------------------------ traces OpenTelemetry
_HEX32 = re.compile(rb"[0-9a-f]{32}")
# Identifiant de la gateway pour la requête en cours : devient l'identifiant de la trace (voir _GatewayIds).
_GATEWAY_TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("gateway_trace_id", default=None)
_tracing_ready = False


def _tracing_enabled() -> bool:
    return os.environ.get("OTEL_SDK_DISABLED", "").lower() != "true"


def setup_tracing(service: str) -> None:
    """Fournisseur de traces du processus : export par lots vers Jaeger (OTLP HTTP). Une seule fois par processus."""
    global _tracing_ready
    if _tracing_ready or not _tracing_enabled():
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: PLC0415
    from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
    from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
    from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: PLC0415
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator  # noqa: PLC0415

    class _GatewayIds(RandomIdGenerator):
        """Trace racine d'une requête venue de la gateway : on reprend son identifiant au lieu d'en tirer un."""

        def generate_trace_id(self) -> int:
            seeded = _GATEWAY_TRACE_ID.get()
            return int(seeded, 16) if seeded else super().generate_trace_id()

    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318").rstrip("/")
    provider = TracerProvider(resource=Resource.create({"service.name": service}), id_generator=_GatewayIds())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces", timeout=2)))
    trace.set_tracer_provider(provider)
    # Jaeger arrêté : l'export échoue sans bloquer les requêtes ; une ligne d'erreur suffit, pas une par essai.
    logging.getLogger("opentelemetry").setLevel(logging.ERROR)

    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # noqa: PLC0415

    def _name_call(span, request) -> None:
        # « POST » seul ne dit rien dans Jaeger : « POST 127.0.0.1:8002 /v1/stock/reserve » (chemin, jamais la requête)
        if span.is_recording():
            method = request.method.decode() if isinstance(request.method, bytes) else request.method
            url = request.url
            host = url.host.decode() if isinstance(url.host, bytes) else url.host
            path = url.path.decode() if isinstance(url.path, bytes) else url.path
            span.update_name(f"{method} {host}:{url.port} {path}")

    # appels entre services : span client + en-tête traceparent
    HTTPXClientInstrumentor().instrument(request_hook=_name_call)
    try:
        from opentelemetry.instrumentation.pymongo import PymongoInstrumentor  # noqa: PLC0415

        PymongoInstrumentor().instrument()  # clients MongoDB créés après cet appel
    except ImportError:  # service sans MongoDB
        pass
    _tracing_ready = True


def trace_sql(engine) -> None:
    """Une étape (span) par requête SQL, rattachée à la requête HTTP en cours. Texte SQL seul, jamais les valeurs."""
    from opentelemetry.trace import SpanKind, Status, StatusCode  # noqa: PLC0415
    from sqlalchemy import event  # noqa: PLC0415

    tracer = trace.get_tracer("market_common.db")

    @event.listens_for(engine, "before_cursor_execute")
    def _start(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else "SQL"
        context._otel_span = tracer.start_span(
            f"SQL {verb}", kind=SpanKind.CLIENT,
            attributes={"db.system": "postgresql", "db.statement": statement[:1000]},
        )

    @event.listens_for(engine, "after_cursor_execute")
    def _end(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        span = getattr(context, "_otel_span", None)
        if span is not None:
            span.end()

    @event.listens_for(engine, "handle_error")
    def _error(exc_context):
        span = getattr(exc_context.execution_context, "_otel_span", None) if exc_context.execution_context else None
        if span is not None:
            span.record_exception(exc_context.original_exception)
            span.set_status(Status(StatusCode.ERROR, type(exc_context.original_exception).__name__))
            span.end()


class TracedFastAPI(FastAPI):
    """FastAPI trace nativement chaque requête (OpenTelemetry, dès que setup_tracing a défini le fournisseur).
    On reprend seulement, avant l'ouverture de la trace, l'identifiant de la gateway (X-Request-Id sans traceparent)."""

    async def __call__(self, scope, receive, send):
        token = None
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            request_id = headers.get(b"x-request-id", b"").lower()
            if b"traceparent" not in headers and _HEX32.fullmatch(request_id):
                token = _GATEWAY_TRACE_ID.set(request_id.decode())
        try:
            await super().__call__(scope, receive, send)
        finally:
            if token is not None:
                _GATEWAY_TRACE_ID.reset(token)


def not_traced(scope) -> bool:
    """Sondes de Prometheus et du tableau de bord (toutes les 5 s) : pas de trace, elles noieraient les vraies."""
    return scope.get("path") in ("/health", "/metrics")


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def instrument(app: FastAPI, service: str) -> None:
    """Ajoute trace_id, logs d'accès, métriques, traces OpenTelemetry, /health et /metrics."""
    setup_logging(service)
    setup_tracing(service)
    access = logging.getLogger("access")
    SERVICE_UP.labels(service).set(1)

    @app.middleware("http")
    async def _observe(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id")
        trace_id = current_trace_id() or request_id or uuid.uuid4().hex
        request.state.trace_id = trace_id
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-Id"] = trace_id
            return response
        finally:
            elapsed = time.perf_counter() - start
            route = request.scope.get("route")
            route_path = getattr(route, "path", "unmatched")
            if route_path not in ("/metrics", "/health"):
                HTTP_REQUESTS.labels(service, request.method, route_path, str(status)).inc()
                HTTP_LATENCY.labels(service, request.method, route_path).observe(elapsed)
                access.info(
                    "requête",
                    extra={
                        "trace_id": trace_id,
                        **({"request_id": request_id} if request_id and request_id != trace_id else {}),
                        "method": request.method,
                        "path": request.url.path,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 1),
                        "user": getattr(request.state, "user_id", None),
                    },
                )

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok", "service": service}

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


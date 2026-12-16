"""API du tableau de bord — port 8006 (onglets Vue d'ensemble, Logistique, Observabilité).

Sources (aucun chiffre écrit à la main) :
- analytics.*  : résultats du job Spark Streaming (fenêtres, état du stock, alertes) — rôle dashboard_svc, lecture seule
- API Stock     : produits sous le seuil (source de vérité PostgreSQL, via l'API du service, jamais ses tables)
- API Catalogue : noms des produits (GraphQL)
- /health et /metrics des services : santé de la plateforme
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from market_common.app import create_app
from market_common.config import SERVICE_URLS, env, pg_url
from market_common.db import make_session_factory
from market_common.errors import ApiError, NotFound
from market_common.resilience import ResilientClient, ServiceTokenProvider
from market_common.security import Principal, require_roles

TZ = ZoneInfo(env("BUSINESS_TIMEZONE"))
REPORTING_CURRENCY = env("REPORTING_CURRENCY")
SATURATION_PCT = float(env("ALERT_SATURATION_PCT"))
STREAM_METRICS_URL = f"http://127.0.0.1:{os.environ.get('STREAM_METRICS_PORT', '8010')}/metrics"
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:9090")
SessionLocal = make_session_factory(pg_url("DASHBOARD_DB_USER", "DASHBOARD_DB_PASSWORD", "dashboard_svc"))

_tokens = ServiceTokenProvider(SERVICE_URLS["auth"], env("DASHBOARD_SVC_API_KEY"))
stock_api = ResilientClient("dashboard-api", "inventory-service", SERVICE_URLS["inventory"], _tokens)
catalog_api = ResilientClient("dashboard-api", "catalog-service", SERVICE_URLS["catalog"], _tokens)

app = create_app("dashboard-api", "Made in Tunisia — Dashboard API", description="Indicateurs temps réel, alertes, logistique, santé")
router = APIRouter(prefix="/v1")

VIEWERS = ("admin", "catalog_manager", "analyst", "logistics")


def _today_start() -> datetime:
    now = datetime.now(TZ)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _rows(sql: str, **params) -> list[dict]:
    with SessionLocal() as s:
        return [dict(r._mapping) for r in s.execute(text(sql), params)]


_names_cache: dict[int, str] = {}
_names_at = 0.0


def product_names() -> dict[int, str]:
    global _names_at
    if time.time() - _names_at > 60 or not _names_cache:
        try:
            r = catalog_api.request("POST", "/v1/graphql", retryable=True,
                                    json={"query": "{ products(limit: 100, filter: {status: null}) { items { productId name } } }"})
            items = r.json()["data"]["products"]["items"]
            _names_cache.clear()
            _names_cache.update({p["productId"]: p["name"] for p in items})
            _names_at = time.time()
        except (ApiError, KeyError, TypeError):
            pass  # dégradation : on garde le cache précédent (ou des noms vides)
    return _names_cache


# ------------------------------------------------------------------ Vue d'ensemble
def _order_totals(start: datetime, end: datetime | None = None) -> dict:
    """Totaux des fenêtres Spark d'une minute commençant dans [start, end) ; sans end, jusqu'à maintenant."""
    m = _rows(
        """SELECT coalesce(sum(orders_created),0) AS created, coalesce(sum(orders_paid),0) AS paid,
                  coalesce(sum(orders_failed),0) AS failed, coalesce(sum(revenue_cents),0) AS revenue,
                  max(updated_at) AS last_update
           FROM analytics.order_metrics
           WHERE window_start >= :start AND (CAST(:end AS timestamptz) IS NULL OR window_start < :end)""",
        start=start, end=end,
    )[0]
    paid, failed, revenue = int(m["paid"]), int(m["failed"]), int(m["revenue"])
    return {
        "orders": int(m["created"]),
        "orders_paid": paid,
        "orders_failed": failed,
        "revenue_cents": revenue,
        "average_basket_cents": revenue // paid if paid else 0,
        "payment_failure_rate": round(100 * failed / max(1, paid + failed), 1),
        "last_update": m["last_update"],
    }


COMPARE_LOOKBACK_DAYS = 30


def _comparison(today_start: datetime) -> dict | None:
    """Même période (de minuit à la même heure) le jour de référence : hier s'il y a eu de l'activité,
    sinon le dernier jour d'activité des 30 derniers jours (la boutique de démo n'est pas ouverte tous les jours)."""
    last = _rows(
        """SELECT max(window_start) AS t FROM analytics.order_metrics
           WHERE window_start < :today AND window_start >= :limit AND orders_created > 0""",
        today=today_start, limit=today_start - timedelta(days=COMPARE_LOOKBACK_DAYS),
    )[0]["t"]
    if last is None:
        return None
    day = last.astimezone(TZ).date()
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    now = datetime.now(TZ)
    end = start.replace(hour=now.hour, minute=now.minute, second=now.second)
    totals = _order_totals(start.astimezone(timezone.utc), end.astimezone(timezone.utc))
    totals.pop("last_update")
    yesterday = (now - timedelta(days=1)).date()
    return {"date": day.isoformat(), "is_yesterday": day == yesterday, "until": end.strftime("%H:%M"), **totals}


@router.get("/dashboard/summary", tags=["dashboard"])
def summary(_: Principal = Depends(require_roles(*VIEWERS))):
    since = _today_start()
    today = _order_totals(since)
    s = _rows(
        """SELECT count(*) AS products,
                  count(*) FILTER (WHERE available <= 0) AS out_of_stock
           FROM (SELECT product_id, sum(quantity - reserved) AS available FROM analytics.stock_state GROUP BY product_id) p"""
    )[0]
    return {
        "date": datetime.now(TZ).date().isoformat(),
        **today,
        "stockout_rate": round(100 * s["out_of_stock"] / s["products"], 1) if s["products"] else 0.0,
        "currency": REPORTING_CURRENCY,
        "source": "spark-streaming → analytics.order_metrics",
        # Le taux de rupture n'a pas d'historique (analytics.stock_state ne garde que l'état courant) : pas comparé.
        "compare": _comparison(since),
    }


@router.get("/dashboard/orders-per-hour", tags=["dashboard"])
def orders_per_hour(_: Principal = Depends(require_roles(*VIEWERS))):
    rows = _rows(
        """SELECT date_trunc('hour', window_start AT TIME ZONE :tz) AS hour,
                  sum(orders_created) AS orders, sum(orders_paid) AS paid, sum(orders_failed) AS failed, sum(revenue_cents) AS revenue_cents
           FROM analytics.order_metrics WHERE window_start >= :since GROUP BY 1 ORDER BY 1""",
        since=_today_start(),
        tz=str(TZ),
    )
    by_hour = {r["hour"].hour: r for r in rows}
    return [
        {
            "hour": h,
            "orders": int(by_hour[h]["orders"]) if h in by_hour else 0,
            "paid": int(by_hour[h]["paid"]) if h in by_hour else 0,
            "failed": int(by_hour[h]["failed"]) if h in by_hour else 0,
            "revenue_cents": int(by_hour[h]["revenue_cents"]) if h in by_hour else 0,
        }
        for h in range(24)
    ]


@router.get("/dashboard/orders-per-minute", tags=["dashboard"])
def orders_per_minute(minutes: int = Query(default=60, ge=5, le=360), _: Principal = Depends(require_roles(*VIEWERS))):
    return _rows(
        """SELECT window_start, orders_created, orders_paid, orders_failed, revenue_cents
           FROM analytics.order_metrics WHERE window_start >= now() - make_interval(mins => :m) ORDER BY window_start""",
        m=minutes,
    )


@router.get("/dashboard/traffic", tags=["dashboard"])
def traffic(minutes: int = Query(default=60, ge=5, le=360), _: Principal = Depends(require_roles(*VIEWERS))):
    return _rows(
        """SELECT window_start, events, sessions, add_to_cart, checkouts
           FROM analytics.click_metrics WHERE window_start >= now() - make_interval(mins => :m) ORDER BY window_start""",
        m=minutes,
    )


@router.get("/dashboard/low-stock", tags=["dashboard"])
def low_stock(_: Principal = Depends(require_roles(*VIEWERS))):
    """Produits bientôt en rupture : lus via l'API Stock (PostgreSQL), noms via le Catalogue."""
    response = stock_api.request("GET", "/v1/stock", params={"low": "true"})
    if response.status_code != 200:
        raise ApiError(502, "UPSTREAM_ERROR", "Lecture du stock impossible")
    names = product_names()
    # Dernier mouvement d'abord : un produit qui vient de s'épuiser est en tête, pas noyé parmi les ruptures anciennes.
    lines = sorted(response.json(), key=lambda l: (datetime.fromisoformat(l["updated_at"]), -l["product_id"]), reverse=True)
    return [{**l, "product_name": names.get(l["product_id"])} for l in lines]


# ------------------------------------------------------------------ Alertes
@router.get("/alerts", tags=["alerts"])
def alerts(
    limit: int = Query(default=30, ge=1, le=200),
    alert_type: str | None = Query(default=None, alias="type"),
    since_minutes: int | None = Query(default=None, ge=1, le=10080),
    _: Principal = Depends(require_roles(*VIEWERS)),
):
    where, params = ["true"], {"limit": limit}
    if alert_type:
        where.append("alert_type = :t")
        params["t"] = alert_type
    if since_minutes:
        where.append("event_time >= now() - make_interval(mins => :m)")
        params["m"] = since_minutes
    rows = _rows(
        f"""SELECT alert_id, alert_type, severity, title, details, event_time, detected_at, acknowledged,
                   extract(epoch FROM detected_at - event_time) AS detection_delay_s
            FROM analytics.alerts WHERE {' AND '.join(where)} ORDER BY event_time DESC LIMIT :limit""",
        **params,
    )
    counts = _rows("SELECT alert_type, count(*) AS n FROM analytics.alerts WHERE event_time >= :since GROUP BY 1", since=_today_start())
    return {"items": _with_product_names(rows), "today_by_type": {c["alert_type"]: c["n"] for c in counts}}


_PRODUCT_IN_TITLE = re.compile(r"\bproduit (\d+)\b")


def _with_product_names(rows: list[dict]) -> list[dict]:
    """Ajoute le nom du produit (lu dans le Catalogue) aux alertes qui en citent un.
    Spark n'écrit que le numéro : il ne doit pas appeler le Catalogue à chaque micro-batch. Le titre enregistré
    reste inchangé en base ; seul le titre renvoyé à l'écran devient « Nom (n° 5) »."""
    names = product_names()
    for r in rows:
        pid = (r.get("details") or {}).get("product_id")
        name = names.get(pid) if isinstance(pid, int) else None
        r["product_name"] = name
        if name:
            r["title"] = _PRODUCT_IN_TITLE.sub(lambda m: f"{name} (n° {m.group(1)})" if int(m.group(1)) == pid else m.group(0), r["title"])
    return rows


@router.post("/alerts/{alert_id}/ack", tags=["alerts"])
def acknowledge(alert_id: str, _: Principal = Depends(require_roles("admin", "logistics"))):
    with SessionLocal() as s:
        n = s.execute(text("UPDATE analytics.alerts SET acknowledged = true WHERE alert_id = :id"), {"id": alert_id}).rowcount
        s.commit()
    if not n:
        raise NotFound("Alerte introuvable")
    return {"alert_id": alert_id, "acknowledged": True}


# ------------------------------------------------------------------ Logistique
@router.get("/logistics/warehouses", tags=["logistics"])
def warehouses(_: Principal = Depends(require_roles("admin", "analyst", "logistics"))):
    """Taux de remplissage calculé à partir du flux stock-events (Kafka → Spark → analytics.stock_state)."""
    rows = _rows(
        """SELECT warehouse_id AS id, warehouse_name AS name, max(capacity_units) AS capacity_units,
                  sum(quantity) AS used_units, sum(reserved) AS reserved_units, count(*) AS stock_lines,
                  count(*) FILTER (WHERE quantity - reserved <= low_threshold) AS low_stock_lines,
                  max(event_time) AS last_event
           FROM analytics.stock_state GROUP BY warehouse_id, warehouse_name ORDER BY warehouse_id"""
    )
    for r in rows:
        r["fill_rate"] = round(100.0 * r["used_units"] / r["capacity_units"], 1) if r["capacity_units"] else 0.0
        r["status"] = "near_saturation" if r["fill_rate"] > SATURATION_PCT else "normal"
    return {"items": rows, "threshold_pct": SATURATION_PCT, "source": "kafka stock-events → spark → analytics.stock_state"}


# ------------------------------------------------------------------ Observabilité
PLATFORM = [
    ("api-gateway", "http://127.0.0.1:8090/health"),
    ("auth-service", f"{SERVICE_URLS['auth']}/health"),
    ("orders-service", f"{SERVICE_URLS['orders']}/health"),
    ("inventory-service", f"{SERVICE_URLS['inventory']}/health"),
    ("payment-service", f"{SERVICE_URLS['payments']}/health"),
    ("catalog-service", f"{SERVICE_URLS['catalog']}/health"),
    ("recommendation-service", "http://127.0.0.1:8007/health"),
    ("batch-engine", "http://127.0.0.1:8008/health"),
]


@router.get("/platform/health", tags=["observability"])
def platform_health(_: Principal = Depends(require_roles("admin", "analyst", "logistics", "catalog_manager"))):
    results = []
    with httpx.Client(timeout=1.5) as client:
        for name, url in PLATFORM:
            start = time.perf_counter()
            try:
                ok = client.get(url).status_code == 200
            except httpx.HTTPError:
                ok = False
            latency = round((time.perf_counter() - start) * 1000, 1)
            results.append({"service": name, "status": "ok" if ok and latency < 500 else "degraded", "latency_ms": latency})
        # Pipeline Kafka/Spark, même règle que Prometheus (platform/prometheus/alerts.yml) : dégradé si le job ne
        # répond pas, si le lag atteint 1000 messages, ou si des messages attendent sans batch depuis 2 min.
        # Sans trafic, Spark ne lance pas de batch : une fraîcheur ancienne avec un lag nul n'est pas une panne.
        last = _rows("SELECT max(updated_at) AS t FROM analytics.order_metrics")[0]["t"]
        age = (datetime.now(timezone.utc) - last).total_seconds() if last else None
        stream = _stream_state(client)
        if stream is None:
            ok = False
        else:
            lag, batch_age = stream
            ok = lag < 1000 and not (lag > 0 and batch_age >= 120)
        results.append({"service": "kafka-pipeline", "status": "ok" if ok else "degraded",
                        "freshness_s": round(age, 1) if age is not None else None,
                        "kafka_lag": stream[0] if stream else None})
    return results


# Une requête Spark par topic, qui lit chaque message une fois : leur débit = débit de Kafka, sans double compte.
TOPIC_READERS = {"order_metrics": "order-events", "click_metrics": "clickstream-events", "stock": "stock-events"}
PLATFORM_KPI_QUERIES = {
    # Toutes les API (hors /metrics), sur 5 min : assez de requêtes pour qu'un centile ait un sens.
    "latency_p95": 'histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{route!="/metrics"}[5m])))',
    "slowest": "topk(1, service:latency_p95_seconds:1m)",
    "error_ratio": 'sum(rate(http_requests_total{status=~"5..", route!="/metrics"}[5m])) / sum(rate(http_requests_total{route!="/metrics"}[5m]))',
    "requests": 'sum(rate(http_requests_total{route!="/metrics"}[5m]))',
    "kafka": 'sum by (query) (rate(stream_input_rows_total{query=~"%s"}[1m]))' % "|".join(TOPIC_READERS),
    "lag": "max(stream_kafka_lag_messages)",
}


def _prometheus(client: httpx.Client, query: str) -> list[dict] | None:
    try:
        r = client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query})
        return r.json()["data"]["result"] if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def _scalar(result: list[dict] | None) -> float | None:
    """Première valeur d'un résultat Prometheus ; None si absent ou NaN (aucune requête dans la période)."""
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else value


@router.get("/platform/kpis", tags=["observability"])
def platform_kpis(_: Principal = Depends(require_roles(*VIEWERS))):
    """Indicateurs de la plateforme pour la Vue d'ensemble, lus dans Prometheus (mêmes objectifs que les alertes :
    p95 < 500 ms, erreurs < 1 %, lag Kafka < 1000). Prometheus arrêté : valeurs nulles, pas d'erreur."""
    with httpx.Client(timeout=2) as client:
        res = {name: _prometheus(client, q) for name, q in PLATFORM_KPI_QUERIES.items()}
    p95, errors, lag = _scalar(res["latency_p95"]), _scalar(res["error_ratio"]), _scalar(res["lag"])
    slowest = (res["slowest"] or [None])[0]
    topics = {topic: 0.0 for topic in TOPIC_READERS.values()}
    topics.update({TOPIC_READERS[r["metric"]["query"]]: round(float(r["value"][1]), 2) for r in res["kafka"] or []})
    return {
        "available": res["requests"] is not None,
        "api_latency_p95_ms": round(p95 * 1000, 1) if p95 is not None else None,
        "slowest_service": {"service": slowest["metric"]["service"], "latency_p95_ms": round(float(slowest["value"][1]) * 1000, 1)} if slowest else None,
        "api_error_rate_pct": round(errors * 100, 2) if errors is not None else (0.0 if res["requests"] else None),
        "api_requests_per_second": round(_scalar(res["requests"]) or 0, 2) if res["requests"] is not None else None,
        "kafka_messages_per_second": round(sum(topics.values()), 2) if res["kafka"] is not None else None,
        "kafka_by_topic": topics,
        "kafka_lag": int(lag) if lag is not None else None,
        "objectives": {"latency_p95_ms": 500, "error_rate_pct": 1, "kafka_lag": 1000},
        "window": "5 min (API), 1 min (Kafka)",
    }


def _stream_state(client: httpx.Client) -> tuple[int, float] | None:
    """(lag Kafka max, secondes depuis le dernier batch) lus sur les métriques du job Spark, None s'il ne répond pas."""
    from prometheus_client.parser import text_string_to_metric_families
    try:
        text = client.get(STREAM_METRICS_URL).text
    except httpx.HTTPError:
        return None
    lags, batches = [0.0], []
    for family in text_string_to_metric_families(text):
        if family.name == "stream_kafka_lag_messages":
            lags += [s.value for s in family.samples]
        elif family.name == "stream_last_batch_timestamp_seconds":
            batches += [s.value for s in family.samples]
    if not batches:
        return None
    return int(max(lags)), time.time() - max(batches)


class GatewayCollector:
    """Métriques de la gateway NGINX pour Prometheus, relevées à chaque scrape (toutes les 5 s) :
    sonde HTTP sur /health (disponibilité, temps de réponse) et compteurs de stub_status (/nginx_status).
    Évite d'installer nginx-prometheus-exporter : NGINX open source n'expose pas de temps de réponse lui-même."""

    def collect(self):
        from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily  # noqa: PLC0415

        up = GaugeMetricFamily("gateway_up", "1 si la gateway répond sur /health")
        latency = GaugeMetricFamily("gateway_probe_duration_seconds", "Temps de réponse de la gateway (sonde /health)")
        active = GaugeMetricFamily("gateway_active_connections", "Connexions ouvertes sur la gateway")
        handled = CounterMetricFamily("gateway_requests", "Requêtes traitées par la gateway (stub_status)")
        try:
            with httpx.Client(timeout=1.5) as client:
                start = time.perf_counter()
                ok = client.get("http://127.0.0.1:8090/health").status_code == 200
                latency.add_metric([], time.perf_counter() - start)
                status = client.get("http://127.0.0.1:8090/nginx_status").text.split()
                # "Active connections: N  server accepts handled requests  A H R  Reading: ..."
                active.add_metric([], float(status[2]))
                handled.add_metric([], float(status[9]))
        except (httpx.HTTPError, IndexError, ValueError):
            ok = False
        up.add_metric([], 1.0 if ok else 0.0)
        yield up
        yield latency
        yield active
        yield handled


def _register_gateway_collector() -> None:
    from prometheus_client import REGISTRY  # noqa: PLC0415

    REGISTRY.register(GatewayCollector())


_register_gateway_collector()
app.include_router(router)

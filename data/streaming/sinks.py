"""Écritures idempotentes vers PostgreSQL (schéma analytics) depuis foreachBatch.

Pourquoi c'est exactly-once côté résultat :
- Spark rejoue un micro-batch non validé après une panne (checkpoint = offsets Kafka + état).
- Chaque écriture ici est idempotente : UPSERT d'une valeur complète (pas d'incrément),
  ou INSERT ... ON CONFLICT DO NOTHING avec un identifiant déterministe.
→ rejouer le même batch donne exactement le même état final.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from spark_common import pg_conninfo

log = logging.getLogger("streaming.sinks")

ORDER_SPIKE_PER_MIN = int(os.environ["ALERT_ORDER_SPIKE_PER_MIN"])
PAYMENT_FAILURE_SPIKE_PER_MIN = int(os.environ["ALERT_PAYMENT_FAILURE_SPIKE_PER_MIN"])
SATURATION_PCT = float(os.environ["ALERT_SATURATION_PCT"])
CURRENCY = os.environ.get("REPORTING_CURRENCY", "EUR")

_conninfo = None
_connections: dict[str, psycopg.Connection] = {}


@contextmanager
def _transaction(sink: str) -> Iterator[psycopg.Cursor]:
    """Une transaction (tout ou rien) sur la connexion gardée ouverte pour ce sink.

    Ouvrir une connexion PostgreSQL crée un processus, lent sous Windows : on ne la rouvre pas à chaque micro-batch.
    Une connexion par sink : les requêtes Spark tournent en parallèle, mais les lots d'une même requête se suivent."""
    global _conninfo
    conn = _connections.get(sink)
    if conn is not None:
        try:
            conn.execute("SELECT 1")  # PostgreSQL redémarré entre deux lots : on rouvre au lieu d'échouer
        except psycopg.Error:
            conn.close()
            conn = None
    if conn is None:
        if _conninfo is None:
            _conninfo = pg_conninfo()
        conn = _connections[sink] = psycopg.connect(_conninfo, autocommit=True)
    with conn.transaction(), conn.cursor() as cur:
        yield cur


def _alert(cur, alert_id, alert_type, severity, title, details, event_time) -> None:
    cur.execute(
        """INSERT INTO analytics.alerts(alert_id, alert_type, severity, title, details, event_time)
           VALUES (%s, %s, %s, %s, %s::jsonb, %s) ON CONFLICT (alert_id) DO NOTHING""",
        (alert_id, alert_type, severity, title, json.dumps(details, default=str), event_time),
    )


# --------------------------------------------------------------------- commandes
def write_order_metrics(batch_df, batch_id: int) -> None:
    rows = batch_df.collect()
    if not rows:
        return
    with _transaction("order_metrics") as cur:
        for r in rows:
            cur.execute(
                """INSERT INTO analytics.order_metrics(window_start, window_end, orders_created, orders_paid, orders_failed, revenue_cents, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (window_start) DO UPDATE SET
                     orders_created = EXCLUDED.orders_created, orders_paid = EXCLUDED.orders_paid,
                     orders_failed = EXCLUDED.orders_failed, revenue_cents = EXCLUDED.revenue_cents, updated_at = now()""",
                (r.window_start, r.window_end, r.orders_created, r.orders_paid, r.orders_failed, r.revenue_cents),
            )
            key = r.window_start.strftime("%Y%m%dT%H%M")
            if r.orders_created >= ORDER_SPIKE_PER_MIN:
                _alert(cur, f"order_spike:{key}", "order_spike", "warning",
                       f"Pic de commandes : {r.orders_created} commandes en une minute",
                       {"orders": r.orders_created, "threshold": ORDER_SPIKE_PER_MIN, "window_start": r.window_start}, r.window_start)
            if r.orders_failed >= PAYMENT_FAILURE_SPIKE_PER_MIN:
                # Tous clients confondus : le signe d'une panne côté prestataire ou banque, pas d'une fraude
                # (la fraude se lit client par client : write_card_testing, et carte volée : write_payment_failures).
                _alert(cur, f"payment_failure_spike:{key}", "payment_failure_spike", "critical",
                       f"Échecs de paiement en série : {r.orders_failed} en une minute, tous clients (prestataire en panne ?)",
                       {"failures": r.orders_failed, "threshold": PAYMENT_FAILURE_SPIKE_PER_MIN, "window_start": r.window_start}, r.window_start)
    log.info("order_metrics batch=%s windows=%s", batch_id, len(rows))


FAILURE_LABELS = {"CARD_DECLINED_INSUFFICIENT_FUNDS": "fonds insuffisants", "CARD_REPORTED_STOLEN": "carte signalée volée",
                  "CARD_UNKNOWN": "carte inconnue"}
CARD_TESTING_MIN_FAILURES = int(os.environ.get("FRAUD_CARD_TESTING_MIN_FAILURES", "3"))
CARD_TESTING_WINDOW_MIN = int(os.environ.get("FRAUD_CARD_TESTING_WINDOW_MIN", "5"))


def write_payment_failures(batch_df, batch_id: int) -> None:
    """Chaque paiement refusé → UNE alerte (ADR-012) :
    - carte signalée volée → « Fraude suspectée » (critique), qui dit aussi que le paiement est refusé ;
    - autre motif → « Paiement refusé » (avertissement).
    Pas les deux pour le même paiement : ce serait la même information affichée deux fois."""
    rows = batch_df.collect()
    if not rows:
        return
    with _transaction("payment_failures") as cur:
        for r in rows:
            amount = f"{r.total_cents / 100:.2f} {r.currency}"
            details = {"order_id": r.order_id, "customer_id": r.customer_id, "total_cents": r.total_cents, "reason": r.failure_reason}
            if r.failure_reason == "CARD_REPORTED_STOLEN":
                _alert(cur, f"fraud_suspected:stolen_card:{r.order_id}", "fraud_suspected", "critical",
                       f"Fraude suspectée : carte signalée volée, paiement refusé — client n° {r.customer_id}, "
                       f"commande {r.order_id} ({amount})",
                       {"rule": "stolen_card", **details}, r.event_time)
            else:
                label = FAILURE_LABELS.get(r.failure_reason, r.failure_reason or "motif inconnu")
                _alert(cur, f"payment_failure:{r.order_id}", "payment_failure", "warning",
                       f"Paiement refusé ({label}) — commande {r.order_id} ({amount})", details, r.event_time)


def write_card_testing(batch_df, batch_id: int) -> None:
    """Fraude « card testing » : un même client accumule des refus en peu de temps (il essaie des cartes).

    Fenêtres glissantes (5 min, pas de 1 min) : une même rafale apparaît dans plusieurs fenêtres. Une seule alerte
    par client et par période : pas de nouvelle alerte si ce client en a déjà une de moins de 5 min avant son dernier
    refus. Rejouer un batch retrouve l'alerte déjà écrite : aucun doublon (exactly-once côté résultat).
    """
    rows = [r for r in batch_df.collect() if r.failures >= CARD_TESTING_MIN_FAILURES]
    if not rows:
        return
    with _transaction("card_testing") as cur:
        for r in rows:
            details = {"rule": "card_testing", "customer_id": r.customer_id, "failures": r.failures,
                       "window_minutes": CARD_TESTING_WINDOW_MIN, "threshold": CARD_TESTING_MIN_FAILURES,
                       "window_start": r.window_start, "last_failure": r.last_failure}
            cur.execute(
                """INSERT INTO analytics.alerts(alert_id, alert_type, severity, title, details, event_time)
                   SELECT %s, 'fraud_suspected', 'critical', %s, %s::jsonb, %s
                   WHERE NOT EXISTS (
                       SELECT 1 FROM analytics.alerts
                       WHERE alert_type = 'fraud_suspected' AND details->>'rule' = 'card_testing'
                         AND details->>'customer_id' = %s
                         AND event_time > %s - make_interval(mins => %s))
                   ON CONFLICT (alert_id) DO NOTHING""",
                (f"fraud_suspected:card_testing:{r.customer_id}:{r.window_start:%Y%m%dT%H%M}",
                 f"Fraude suspectée : client n° {r.customer_id}, {r.failures} paiements refusés en {CARD_TESTING_WINDOW_MIN} min (test de cartes)",
                 json.dumps(details, default=str), r.last_failure,
                 str(r.customer_id), r.last_failure, CARD_TESTING_WINDOW_MIN),
            )
    log.info("card_testing batch=%s clients=%s", batch_id, len(rows))


# --------------------------------------------------------------------- trafic / paniers
def write_click_metrics(batch_df, batch_id: int) -> None:
    rows = batch_df.collect()
    if not rows:
        return
    with _transaction("click_metrics") as cur:
        for r in rows:
            cur.execute(
                """INSERT INTO analytics.click_metrics(window_start, window_end, events, sessions, add_to_cart, checkouts, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (window_start) DO UPDATE SET events = EXCLUDED.events, sessions = EXCLUDED.sessions,
                     add_to_cart = EXCLUDED.add_to_cart, checkouts = EXCLUDED.checkouts, updated_at = now()""",
                (r.window_start, r.window_end, r.events, r.sessions, r.add_to_cart, r.checkouts),
            )


def write_abandoned_carts(batch_df, batch_id: int) -> None:
    rows = batch_df.collect()
    if not rows:
        return
    with _transaction("abandoned_carts") as cur:
        for r in rows:
            value = (r.cart_value_cents or 0) / 100
            # Début de session dans l'identifiant : un même visiteur de la boutique (même session_id) peut abandonner
            # deux paniers à quelques minutes d'écart. Toujours déterministe : un batch rejoué ne crée pas de doublon.
            _alert(cur, f"abandoned_cart:{r.session_id}:{r.session_start:%Y%m%dT%H%M%S}", "abandoned_cart", "info",
                   f"Panier abandonné : {r.cart_items} article(s), {value:.2f} {CURRENCY}",
                   {"session_id": r.session_id, "customer_id": r.customer_id, "cart_items": r.cart_items,
                    "cart_value_cents": r.cart_value_cents, "session_start": r.session_start, "session_end": r.session_end}, r.session_end)
    log.info("abandoned_carts batch=%s carts=%s", batch_id, len(rows))


# --------------------------------------------------------------------- stock / entrepôts
def write_stock(batch_df, batch_id: int) -> None:
    """Dernier état par (produit, entrepôt) — mis à jour seulement si l'événement est plus récent."""
    rows = batch_df.collect()
    if not rows:
        return
    with _transaction("stock") as cur:
        for r in rows:
            cur.execute(
                """INSERT INTO analytics.stock_state(product_id, warehouse_id, warehouse_name, capacity_units, quantity, reserved, low_threshold, event_time)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (product_id, warehouse_id) DO UPDATE SET
                     warehouse_name = EXCLUDED.warehouse_name, capacity_units = EXCLUDED.capacity_units,
                     quantity = EXCLUDED.quantity, reserved = EXCLUDED.reserved, low_threshold = EXCLUDED.low_threshold,
                     event_time = EXCLUDED.event_time
                   WHERE analytics.stock_state.event_time <= EXCLUDED.event_time""",
                (r.product_id, r.warehouse_id, r.warehouse_name, r.capacity_units, r.quantity, r.reserved, r.low_threshold, r.event_time),
            )
            available = r.quantity - r.reserved
            if available <= r.low_threshold and r.event_type != "stock_snapshot":
                hour = r.event_time.strftime("%Y%m%dT%H")
                out = available <= 0  # 0 disponible : rupture réelle, pas « proche »
                severity = "critical" if out else "warning"
                title = (f"En rupture — produit {r.product_id} à {r.warehouse_name} : plus aucun disponible" if out else
                         f"Rupture proche — produit {r.product_id} à {r.warehouse_name} : {available} disponible(s)")
                # Identifiant distinct pour la rupture : passer de « proche » à « en rupture » dans l'heure crée bien une alerte.
                kind = "out" if out else "low"
                _alert(cur, f"low_stock:{kind}:{r.product_id}:{r.warehouse_id}:{hour}", "low_stock", severity, title,
                       {"product_id": r.product_id, "warehouse_id": r.warehouse_id, "warehouse": r.warehouse_name,
                        "available": available, "threshold": r.low_threshold}, r.event_time)

        # Taux de remplissage recalculé sur l'état complet, alerte au-dessus du seuil
        cur.execute(
            """SELECT warehouse_id, warehouse_name, max(capacity_units), sum(quantity), max(event_time)
               FROM analytics.stock_state GROUP BY warehouse_id, warehouse_name"""
        )
        for warehouse_id, name, capacity, used, last_event in cur.fetchall():
            rate = 100.0 * used / capacity if capacity else 0
            if rate > SATURATION_PCT:
                _alert(cur, f"warehouse_saturation:{warehouse_id}:{last_event:%Y%m%dT%H}", "warehouse_saturation", "warning",
                       f"Entrepôt {name} proche de la saturation : {rate:.1f} %",
                       {"warehouse_id": warehouse_id, "warehouse": name, "fill_rate": round(rate, 1), "used_units": used, "capacity_units": capacity}, last_event)
    log.info("stock batch=%s events=%s", batch_id, len(rows))

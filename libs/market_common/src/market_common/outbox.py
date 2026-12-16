"""Outbox transactionnel : un événement Kafka n'existe que si l'écriture métier est validée, et inversement.

Écriture (dans le service, AVANT le commit) :
    add_event(session, "orders.outbox", TOPIC_ORDERS, order.id, envelope(...))
L'événement est une ligne de la table outbox du schéma du service, écrite dans la même transaction que la
commande ou le stock : un commit enregistre les deux, un rollback n'enregistre aucun des deux.

Publication (OutboxRelay, un fil de fond par service) :
- réveillé juste après chaque commit qui a écrit un événement, et toutes les POLL_S sinon ;
- lit les lignes en attente dans l'ordre (id), les envoie à Kafka et attend l'accusé (acks=all) ;
- ne marque publiées que les lignes acquittées, sans trou, ce qui garde l'ordre par clé ;
- Kafka arrêté : les lignes attendent, nouvel essai avec une attente croissante (1 s jusqu'à 30 s) ;
- purge les lignes publiées depuis plus de OUTBOX_RETENTION_HOURS.
Garantie : au moins une fois. Un crash entre l'accusé et le marquage renvoie la ligne : les consommateurs
dédoublonnent par event_id (Spark) ou par commande (graphe Neo4j). Voir ADR-010.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

from prometheus_client import Counter, Gauge
from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker

from .config import env
from .events import EventPublisher

log = logging.getLogger("outbox")

OUTBOX_PENDING = Gauge("outbox_pending_events", "Événements écrits dans l'outbox, pas encore publiés dans Kafka")
OUTBOX_OLDEST = Gauge("outbox_oldest_pending_seconds", "Âge du plus ancien événement en attente (0 si aucun)")
OUTBOX_RELAYED = Counter("outbox_relayed_total", "Événements publiés par le relais outbox")
OUTBOX_FAILURES = Counter("outbox_relay_failures_total", "Tentatives de publication échouées (Kafka indisponible)")
OUTBOX_LAST_ERROR = Gauge("outbox_relay_last_failure_timestamp_seconds", "Heure du dernier échec du relais")

KAFKA_ENABLED = env("KAFKA_ENABLED", "true").lower() == "true"
BATCH = 200
POLL_S = 2.0
MAX_BACKOFF_S = 30.0
PURGE_EVERY_S = 600
RETENTION_HOURS = int(env("OUTBOX_RETENTION_HOURS", "72"))

_relays: list["OutboxRelay"] = []


def add_event(session: Session, table: str, topic: str, key: str | int, payload: dict) -> None:
    """Ajoute l'événement à la transaction en cours. À appeler AVANT session.commit()."""
    if not KAFKA_ENABLED:
        return
    session.execute(
        text(f"INSERT INTO {table} (topic, msg_key, event_type, payload) VALUES (:topic, :key, :type, CAST(:payload AS jsonb))"),
        {"topic": topic, "key": str(key), "type": payload.get("event_type", "?"), "payload": json.dumps(payload)},
    )
    session.info["outbox_dirty"] = True


@event.listens_for(Session, "after_commit")
def _wake_relays(session: Session) -> None:
    # Après le commit seulement : le relais ne peut pas lire (ni publier) une ligne pas encore validée.
    if session.info.pop("outbox_dirty", False):
        for relay in _relays:
            relay.wake()


@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop("outbox_dirty", None)  # les événements sont annulés avec la transaction


class OutboxRelay:
    def __init__(self, session_factory: sessionmaker[Session], table: str, client_id: str):
        self.sessions = session_factory
        self.table = table
        self.publisher = EventPublisher(f"{client_id}-outbox")
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backoff = 0.0
        self._last_purge = 0.0

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if not KAFKA_ENABLED or self._thread:
            return
        _relays.append(self)
        self._thread = threading.Thread(target=self._run, name=f"outbox-{self.table}", daemon=True)
        self._thread.start()
        log.info("relais outbox démarré", extra={"table": self.table})

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=15)
        if self in _relays:
            _relays.remove(self)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()  # avant la lecture : un commit pendant l'envoi relancera aussitôt un tour
            self._refresh_gauges()  # aussi avant l'envoi, qui peut attendre Kafka jusqu'à 10 s
            try:
                sent = self.relay_once()
                self._backoff = 0.0
                if sent == BATCH:
                    continue  # encore du retard à rattraper : on enchaîne
            except Exception as exc:  # Kafka ou base indisponible : on garde les lignes et on réessaie
                OUTBOX_FAILURES.inc()
                OUTBOX_LAST_ERROR.set(time.time())
                self._backoff = min(MAX_BACKOFF_S, max(1.0, self._backoff * 2))
                log.error("relais outbox en échec, nouvel essai", extra={"table": self.table, "error": str(exc), "retry_in_s": self._backoff})
            self._refresh_gauges()
            if time.monotonic() - self._last_purge > PURGE_EVERY_S:
                self._purge()
            if self._backoff:
                self._stop.wait(self._backoff)  # Kafka en panne : un commit ne doit pas raccourcir l'attente
            else:
                self._wake.wait(POLL_S)

    def relay_once(self) -> int:
        """Publie un lot d'événements en attente. Renvoie le nombre publié ; lève une exception si Kafka refuse."""
        with self.sessions() as session:
            rows = session.execute(
                text(f"SELECT id, topic, msg_key, event_type, payload::text FROM {self.table} "
                     "WHERE published_at IS NULL ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED"),
                {"n": BATCH},
            ).all()
            if not rows:
                session.rollback()
                return 0
            delivered, error = self.publisher.deliver([(r.topic, r.msg_key, r.event_type, r.payload) for r in rows])
            if delivered:
                session.execute(
                    text(f"UPDATE {self.table} SET published_at = now(), attempts = attempts + 1 WHERE id = ANY(:ids)"),
                    {"ids": [r.id for r in rows[:delivered]]},
                )
                OUTBOX_RELAYED.inc(delivered)
            if error:
                session.execute(
                    text(f"UPDATE {self.table} SET attempts = attempts + 1, last_error = :err WHERE id = :id"),
                    {"id": rows[delivered].id, "err": error[:500]},
                )
            session.commit()
        if error:
            raise RuntimeError(f"{len(rows) - delivered} événement(s) non acquittés par Kafka : {error}")
        return delivered

    def _refresh_gauges(self) -> None:
        try:
            with self.sessions() as session:
                count, oldest = session.execute(
                    text(f"SELECT count(*), min(created_at) FROM {self.table} WHERE published_at IS NULL")
                ).one()
            OUTBOX_PENDING.set(count)
            OUTBOX_OLDEST.set((datetime.now(timezone.utc) - oldest).total_seconds() if oldest else 0)
        except Exception:  # base indisponible : les jauges gardent leur dernière valeur, l'alerte ServiceDown prend le relais
            pass

    def _purge(self) -> None:
        self._last_purge = time.monotonic()
        try:
            with self.sessions() as session:
                n = session.execute(
                    text(f"DELETE FROM {self.table} WHERE published_at < now() - make_interval(hours => :h)"),
                    {"h": RETENTION_HOURS},
                ).rowcount
                session.commit()
            if n:
                log.info("outbox purgée", extra={"table": self.table, "deleted": n})
        except Exception as exc:
            log.warning("purge de l'outbox impossible", extra={"table": self.table, "error": str(exc)})

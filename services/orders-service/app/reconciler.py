"""Job de réconciliation de la Saga : termine les commandes dont une étape n'a pas pu être confirmée.

Tourne en tâche de fond dans le service Commandes (toutes les RECONCILE_INTERVAL_S secondes) et traite les
lignes dues de orders.saga_compensations, une par transaction (FOR UPDATE SKIP LOCKED : deux instances du
service ne traitent jamais la même ligne).

action = release_stock : rendre le stock d'une commande en échec (POST /v1/stock/release, idempotent).
  - « released »          → terminé : le stock est rendu (ou l'était déjà) ;
  - « nothing_reserved »  → terminé seulement après le délai de sécurité RECONCILE_GRACE_S : avant, une
                            réservation partie avant le timeout peut encore être écrite par le service Stock ;
  - 409 (déjà confirmée)  → terminé en « needs_review » : commande en échec mais stock sorti, à vérifier
                            par un humain (alerte Prometheus) ; on ne « corrige » pas à l'aveugle.

action = check_payment : paiement à l'issue incertaine (requête partie, réponse perdue). La commande est restée
pending avec son stock réservé. On relit le paiement par sa clé d'idempotence (GET, jamais d'encaissement) :
  - payé                  → stock confirmé, commande paid ;
  - refusé                → stock rendu, commande payment_failed ;
  - absent                → idem après le délai de sécurité (avant : la requête peut encore arriver) ;
  - payé, mais Stock refuse la confirmation (404, 409) → « needs_review » : on ne réessaie pas sans fin.

Saga interrompue (service arrêté ou erreur imprévue entre deux étapes) : la commande est pending et personne ne s'en
occupe. Une commande pending depuis plus de STALE_PENDING_S reçoit donc une ligne check_payment, traitée comme ci-dessus.

Service appelé injoignable → nouvel essai plus tard, attente doublée à chaque échec (plafond 5 min).
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from prometheus_client import Counter, Gauge
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from market_common.config import env_int
from market_common.errors import ApiError

from .models import Order, SagaCompensation
from .clients import PAYMENT_DEADLINE_S
from .service import payment_key_for

log = logging.getLogger("reconciler")

INTERVAL_S = env_int("RECONCILE_INTERVAL_S", 10)
GRACE_S = env_int("RECONCILE_GRACE_S", 60)  # >> timeout client (2 s) x 3 essais
STALE_PENDING_S = env_int("RECONCILE_STALE_PENDING_S", 180)  # >> durée maximale d'une Saga en cours
MAX_BACKOFF_S = 300

# « Aucun paiement trouvé » n'est une certitude que si plus aucun paiement ne peut apparaître : le Paiement refuse
# toute demande traitée après son échéance. Le délai de sécurité doit donc la dépasser nettement (commande 402010).
if GRACE_S < PAYMENT_DEADLINE_S + 15:
    raise RuntimeError(f"RECONCILE_GRACE_S ({GRACE_S} s) doit dépasser PAYMENT_DEADLINE_S ({PAYMENT_DEADLINE_S} s) d'au moins 15 s")

PENDING = Gauge("saga_compensations_pending", "Compensations Saga pas encore confirmées", ["action"])
OLDEST = Gauge("saga_compensation_oldest_pending_seconds", "Âge de la plus ancienne compensation non confirmée (0 si aucune)")
RECONCILED = Counter("saga_reconciliations_total", "Résultats du job de réconciliation", ["action", "outcome"])
INTERRUPTED = Counter("saga_interrupted_total", "Sagas interrompues reprises par le job de réconciliation")


class Reconciler:
    def __init__(self, session_factory, stock_client, payment_client, service_factory):
        """service_factory(session) → OrdersService : la décision finale passe par la logique de la Saga
        (statut, événement Kafka, compensation), pas par une copie dans ce job."""
        self.session_factory = session_factory
        self.stock = stock_client
        self.payments = payment_client
        self.service_factory = service_factory
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="saga-reconciler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        log.info("job de réconciliation démarré", extra={"interval_s": INTERVAL_S, "grace_s": GRACE_S})
        while not self._stop.wait(INTERVAL_S):
            try:
                self.run_once()
            except Exception:  # base injoignable... : on réessaie au tour suivant, sans arrêter le job
                log.exception("tour de réconciliation en échec")

    def run_once(self) -> dict[str, int]:
        done: dict[str, int] = {}
        self._adopt_interrupted()
        now = datetime.now(timezone.utc)
        with self.session_factory() as session:
            due_ids = session.scalars(
                select(SagaCompensation.order_id)
                .where(SagaCompensation.done_at.is_(None), SagaCompensation.next_attempt_at <= now)
                .order_by(SagaCompensation.next_attempt_at)
                .limit(50)
            ).all()
        for order_id in due_ids:
            with self.session_factory() as session:
                row = session.scalars(
                    select(SagaCompensation).where(SagaCompensation.order_id == order_id, SagaCompensation.done_at.is_(None))
                    .with_for_update(skip_locked=True)
                ).first()
                if row is None:  # traitée entre-temps par une autre instance
                    continue
                row.attempts += 1
                if row.action == "check_payment":
                    outcome = self._check_payment(session, row, now)
                else:
                    outcome = self._release_stock(row, now)
                session.commit()
            RECONCILED.labels(row.action, outcome).inc()
            done[outcome] = done.get(outcome, 0) + 1
        self._update_gauges(now)
        return done

    # ---------------------------------------------------------------- Sagas interrompues
    def _adopt_interrupted(self) -> None:
        limit = datetime.now(timezone.utc) - timedelta(seconds=STALE_PENDING_S)
        comp = SagaCompensation
        # Une compensation de stock déjà terminée peut être suivie d'un arrêt avant le changement de statut : on la
        # reprend aussi. Une ligne check_payment terminée (needs_review) attend un humain : on n'y touche pas.
        resumable = and_(comp.done_at.is_not(None), comp.action == "release_stock")
        with self.session_factory() as session:
            orders = session.execute(
                select(Order.id, Order.idempotency_key)
                .outerjoin(comp, comp.order_id == Order.id)
                .where(Order.status == "pending", Order.created_at < limit, or_(comp.order_id.is_(None), resumable))
                .order_by(Order.created_at)
                .limit(50)
            ).all()
            for order_id, order_key in orders:
                fields = dict(reason="SAGA_INTERRUPTED", action="check_payment", payment_key=payment_key_for(order_key), attempts=0,
                              last_error=None, created_at=func.now(), next_attempt_at=func.now(), done_at=None, outcome=None)
                adopted = session.execute(
                    insert(comp).values(order_id=order_id, **fields)
                    .on_conflict_do_update(index_elements=[comp.order_id], set_=fields, where=resumable)
                )
                if adopted.rowcount:
                    INTERRUPTED.inc()
                    log.warning("Saga interrompue reprise", extra={"order_id": order_id})
            session.commit()

    # ---------------------------------------------------------------- stock à rendre
    def _release_stock(self, row: SagaCompensation, now: datetime) -> str:
        try:
            result = self.stock.release(row.order_id)
        except ApiError as exc:
            if exc.status_code == 409:
                self._finish(row, now, "needs_review", f"{exc.code}: {exc.message}")
                log.error("compensation impossible : réservation déjà confirmée, à vérifier", extra={"order_id": row.order_id})
                return "needs_review"
            return self._retry_later(row, now, exc)
        if result == "released":
            self._finish(row, now, "released")
            log.warning("compensation rattrapée : stock rendu", extra={"order_id": row.order_id, "reason": row.reason, "attempts": row.attempts})
            return "released"
        if now - row.created_at >= timedelta(seconds=GRACE_S):
            self._finish(row, now, "nothing_reserved")
            return "nothing_reserved"
        row.next_attempt_at = now + timedelta(seconds=INTERVAL_S)
        return "waiting"

    # ---------------------------------------------------------------- paiement incertain
    def _check_payment(self, session, row: SagaCompensation, now: datetime) -> str:
        try:
            payment = self.payments.find(row.payment_key)
        except ApiError as exc:
            return self._retry_later(row, now, exc)
        if payment is None and now - row.created_at < timedelta(seconds=GRACE_S):
            row.next_attempt_at = now + timedelta(seconds=INTERVAL_S)  # la requête de paiement peut encore arriver
            return "waiting"
        order = session.scalars(select(Order).where(Order.id == row.order_id)).first()
        if order is None or order.status != "pending":  # déjà tranchée (ne devrait pas arriver)
            self._finish(row, now, "needs_review", f"commande introuvable ou déjà {getattr(order, 'status', None)}")
            return "needs_review"
        try:
            outcome = self.service_factory(session).settle_uncertain_payment(order, payment)
        except ApiError as exc:
            order_id = row.order_id
            session.rollback()
            row = session.get(SagaCompensation, order_id)
            row.attempts += 1  # annulé par le rollback : sans cela, l'attente ne doublerait jamais
            if exc.status_code in (404, 409):  # refus définitif de Stock : réessayer ne changera rien
                self._finish(row, now, "needs_review", f"{exc.code}: {exc.message}")
                log.error("commande impossible à terminer, à vérifier", extra={"order_id": order_id, "error": exc.code})
                return "needs_review"
            return self._retry_later(row, now, exc)  # Stock injoignable : on recommencera (opérations idempotentes)
        row = session.get(SagaCompensation, row.order_id)  # la Saga a pu valider la transaction
        self._finish(row, now, outcome)
        log.warning("paiement incertain tranché", extra={"order_id": row.order_id, "outcome": outcome, "attempts": row.attempts})
        return outcome

    # ---------------------------------------------------------------- outils
    @staticmethod
    def _retry_later(row: SagaCompensation, now: datetime, exc: ApiError) -> str:
        row.last_error = f"{exc.code}: {exc.message}"
        row.next_attempt_at = now + timedelta(seconds=min(MAX_BACKOFF_S, INTERVAL_S * 2 ** min(row.attempts, 10)))
        return "retry"

    @staticmethod
    def _finish(row: SagaCompensation, now: datetime, outcome: str, error: str | None = None) -> None:
        row.done_at, row.outcome = now, outcome
        if error:
            row.last_error = error

    def _update_gauges(self, now: datetime) -> None:
        with self.session_factory() as session:
            rows = session.execute(
                select(SagaCompensation.action, func.count(), func.min(SagaCompensation.created_at))
                .where(SagaCompensation.done_at.is_(None))
                .group_by(SagaCompensation.action)
            ).all()
        counts = {a: n for a, n, _ in rows}
        for action in ("release_stock", "check_payment"):
            PENDING.labels(action).set(counts.get(action, 0))
        oldest = min((o for _, _, o in rows), default=None)
        OLDEST.set((now - oldest).total_seconds() if oldest else 0)

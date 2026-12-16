"""Logique métier des commandes : création atomique, idempotence et Saga orchestrée.

Saga (orchestration par le service Commandes) :
  1. prix lus dans le Catalogue (jamais fournis par le client)
  2. commande + lignes + clé d'idempotence enregistrées dans UNE transaction (statut pending)
  3. réservation du stock              → échec : commande cancelled (rien à compenser)
  4. paiement (clé d'idempotence)      → échec : compensation = stock rendu, statut payment_failed
  5. confirmation du stock (commit)    → statut paid
Compensation non confirmée (Stock en panne, ou réservation expirée côté client qui a pu arriver après) :
enregistrée dans orders.saga_compensations et reprise par le job de réconciliation (reconciler.py).
Même chose si l'étape 5 n'est pas confirmée, ou si le service s'arrête en pleine Saga : la commande reste pending et
le job la termine.
Événements Kafka : écrits dans orders.outbox dans la transaction de chaque changement d'état, puis publiés par
le relais outbox (ADR-010) ; une commande enregistrée a toujours son événement, même si Kafka était arrêté.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from prometheus_client import Counter
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from market_common.errors import ApiError, Conflict, NotFound
from market_common.events import TOPIC_ORDERS, envelope
from market_common.outbox import add_event

from .clients import CatalogClient, PaymentClient, StockClient
from .models import Customer, IdempotencyKey, Order, OrderItem, SagaCompensation
from .repository import OrdersRepository

log = logging.getLogger("orders")

ORDERS_CREATED = Counter("orders_created_total", "Commandes par statut final", ["status"])
SAGA_COMPENSATIONS = Counter("saga_compensations_total", "Compensations Saga exécutées", ["reason"])

TRANSITIONS = {"paid": {"preparing"}, "preparing": {"shipped"}, "shipped": {"delivered"}}
EVENT_TYPES = {"pending": "order_created", "paid": "order_paid", "payment_failed": "order_payment_failed", "cancelled": "order_cancelled"}

catalog = CatalogClient()
stock = StockClient()
payments = PaymentClient()
OUTBOX = "orders.outbox"


def payment_key_for(order_key: uuid.UUID) -> uuid.UUID:
    """Clé du paiement, dérivée de celle de la commande : un rejeu ne paie jamais deux fois, et le job de
    réconciliation peut la recalculer pour retrouver le paiement d'une Saga interrompue."""
    return uuid.uuid5(order_key, "payment")


def publish_order_event(session: Session, order: Order, event_type: str | None = None) -> None:
    """Écrit l'événement dans l'outbox, DANS la transaction en cours (à appeler juste avant le commit) :
    il est enregistré avec la commande, ou pas du tout. Le relais (market_common.outbox) le publie ensuite."""
    add_event(
        session,
        OUTBOX,
        TOPIC_ORDERS,
        order.id,
        envelope(
            event_type or EVENT_TYPES.get(order.status, "order_status_changed"),
            order_id=order.id,
            customer_id=order.customer_id,
            status=order.status,
            total_cents=order.total_cents,
            currency=order.currency.strip(),
            items_count=sum(i.quantity for i in order.items),
            failure_reason=order.failure_reason,
            items=[{"product_id": i.product_id, "quantity": i.quantity} for i in order.items],
        ),
    )


class OrdersService:
    def __init__(self, session: Session, trace_id: str | None = None):
        self.session = session
        self.repo = OrdersRepository(session)
        self.trace_id = trace_id

    # ------------------------------------------------------------ création
    def create(self, customer_id: int, items: list[tuple[int, int]], currency: str | None, key: uuid.UUID,
               card_number: str | None = None) -> tuple[Order, bool]:
        """Renvoie (commande, créée_maintenant). Une clé déjà vue renvoie la commande existante."""
        existing = self.repo.order_by_key(key)
        if existing:
            if existing.customer_id != customer_id:
                # Rejouer la clé d'un autre client ne doit jamais renvoyer sa commande.
                raise Conflict("IDEMPOTENCY_KEY_REUSED", "Cette Idempotency-Key a déjà servi pour une autre commande")
            return existing, False

        if not self.repo.customer(customer_id):
            raise NotFound(f"Client {customer_id} introuvable")

        quantities: dict[int, int] = {}
        for product_id, quantity in items:
            quantities[product_id] = quantities.get(product_id, 0) + quantity

        products = catalog.products(sorted(quantities), self.trace_id)
        for product_id in quantities:
            product = products.get(product_id)
            if not product or product["status"] != "ACTIVE":
                raise NotFound(f"Produit {product_id} introuvable ou archivé")
        currencies = {products[p]["currency"] for p in quantities}
        if len(currencies) > 1 or (currency and currency not in currencies):
            raise ApiError(400, "CURRENCY_MISMATCH", "Tous les produits d'une commande doivent être dans la même devise")
        order_currency = currencies.pop()

        order = self._insert(customer_id, quantities, products, order_currency, key)
        if order is None:  # course : la même clé vient d'être enregistrée par une requête jumelle
            return self.repo.order_by_key(key), False
        self._run_saga(order, key, card_number)
        return order, True

    def _insert(self, customer_id, quantities, products, currency, key) -> Order | None:
        """Commande + lignes + clé d'idempotence : tout est écrit, ou rien."""
        now = datetime.now(timezone.utc)
        order = Order(customer_id=customer_id, created_at=now, status="pending", currency=currency, idempotency_key=key)
        for product_id, quantity in quantities.items():
            order.items.append(
                OrderItem(product_id=product_id, quantity=quantity, unit_price_cents=products[product_id]["priceCents"], order_created_at=now)
            )
        order.total_cents = sum(i.quantity * i.unit_price_cents for i in order.items)
        try:
            self.session.add(order)
            self.session.flush()  # obtient order.id
            self.session.add(IdempotencyKey(idempotency_key=key, order_id=order.id, order_created_at=now))
            publish_order_event(self.session, order, "order_created")
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            return None
        log.info("commande enregistrée", extra={"order_id": order.id, "total_cents": order.total_cents, "trace_id": self.trace_id})
        return order

    def _set_status(self, order: Order, status: str, reason: str | None = None) -> None:
        order.status = status
        order.failure_reason = reason
        publish_order_event(self.session, order)
        self.session.commit()
        ORDERS_CREATED.labels(status).inc()

    def _run_saga(self, order: Order, key: uuid.UUID, card_number: str | None = None) -> None:
        # Le numéro de carte n'est jamais gardé (ni sur la commande, ni dans les journaux, ni dans Kafka) : le job de
        # réconciliation ne repaie jamais, il relit le paiement par sa clé (payments.find). Seul cet appel en a besoin.
        lines = [{"product_id": i.product_id, "quantity": i.quantity} for i in order.items]

        # étape 3 : réserver
        try:
            stock.reserve(order.id, lines, self.trace_id)
        except ApiError as exc:
            if exc.status_code in (404, 409):  # refus définitif de Stock (inconnu ou rupture) : rien n'est réservé
                self._set_status(order, "cancelled", exc.code)
                raise ApiError(exc.status_code, exc.code, exc.message)
            # Stock injoignable : la réservation a peut-être réussi (ou réussira) après le timeout → on rend, par
            # sécurité, et le job de réconciliation revérifie même si Stock répond « rien à rendre ».
            self._compensate(order, "STOCK_UNAVAILABLE", reservation_uncertain=True)
            self._set_status(order, "cancelled", "STOCK_UNAVAILABLE")
            raise

        # étape 4 : payer
        payment_key = payment_key_for(key)
        try:
            payment = payments.pay(order.id, order.total_cents, order.currency, payment_key, card_number, self.trace_id)
        except ApiError as exc:
            if getattr(exc, "maybe_processed", False):
                # La requête est partie mais la réponse s'est perdue : le client a peut-être payé. Annuler maintenant
                # pourrait rendre le stock d'une commande payée. On garde la réservation, la commande reste pending,
                # et le job de réconciliation relit le paiement (par sa clé) pour trancher.
                self._leave_pending(order, "PAYMENT_UNCERTAIN", payment_key, exc)
                return
            # Certain : la requête n'est pas partie (circuit ouvert, connexion refusée) ou le Paiement l'a refusée
            # sans rien écrire (4xx, ex. DEADLINE_EXCEEDED : échéance dépassée) → personne n'a payé.
            reason = exc.code if exc.status_code < 500 else "PAYMENT_UNAVAILABLE"
            self._compensate(order, reason)
            self._set_status(order, "payment_failed", reason)
            return

        if payment["status"] != "succeeded":
            self._compensate(order, payment.get("failure_reason") or "PAYMENT_REFUSED")
            self._set_status(order, "payment_failed", payment.get("failure_reason"))
            return

        # étape 5 : le stock réservé sort définitivement
        try:
            stock.commit(order.id, self.trace_id)
        except ApiError as exc:
            # Le client a payé : ni échec ni stock rendu. Le job confirmera le stock (commit idempotent) puis passera
            # la commande à paid ; si Stock refuse (réservation absente ou rendue), il demandera une vérification.
            self._leave_pending(order, "STOCK_COMMIT_UNCONFIRMED", payment_key, exc)
            return
        self._set_status(order, "paid")

    def _leave_pending(self, order: Order, reason: str, payment_key: uuid.UUID, exc: ApiError) -> None:
        """La commande reste pending, stock réservé ; le job de réconciliation relit le paiement et la termine."""
        order.failure_reason = reason
        self.session.add(SagaCompensation(order_id=order.id, reason=reason, action="check_payment",
                                          payment_key=payment_key, last_error=f"{exc.code}: {exc.message}"))
        self.session.commit()
        log.error("commande à l'issue incertaine, confiée au job de réconciliation",
                  extra={"order_id": order.id, "reason": reason, "trace_id": self.trace_id})

    def _compensate(self, order: Order, reason: str, reservation_uncertain: bool = False) -> None:
        """Rend le stock réservé. Si ce n'est pas confirmé, la compensation est ENREGISTRÉE en base
        (orders.saga_compensations) et reprise par le job de réconciliation jusqu'à confirmation."""
        try:
            result = stock.release(order.id, self.trace_id)
        except ApiError as exc:
            self._schedule_compensation(order, reason, f"{exc.code}: {exc.message}")
            log.error("compensation impossible, confiée au job de réconciliation", extra={"order_id": order.id, "reason": reason, "trace_id": self.trace_id})
            return
        SAGA_COMPENSATIONS.labels(reason).inc()
        if result == "nothing_reserved" and reservation_uncertain:
            # La réservation a pu être écrite après notre timeout : « rien à rendre » n'est pas encore une preuve.
            self._schedule_compensation(order, reason, "réservation incertaine : revérification")
        log.warning("compensation Saga", extra={"order_id": order.id, "reason": reason, "result": result, "trace_id": self.trace_id})

    def settle_uncertain_payment(self, order: Order, payment: dict | None) -> str:
        """Appelé par le job de réconciliation une fois l'issue du paiement connue.
        payment = paiement relu par sa clé, ou None (aucun paiement, délai de sécurité écoulé)."""
        if payment and payment["status"] == "succeeded":
            stock.commit(order.id, self.trace_id)  # la réservation a été gardée : la pièce sort maintenant
            self._set_status(order, "paid")
            return "paid"
        reason = (payment or {}).get("failure_reason") or "PAYMENT_UNAVAILABLE"
        # Appel direct (pas _compensate) : si Stock est injoignable, l'erreur remonte au job, qui réessaiera ;
        # la commande reste pending tant que le stock n'est pas rendu.
        stock.release(order.id, self.trace_id)
        SAGA_COMPENSATIONS.labels(reason).inc()
        self._set_status(order, "payment_failed", reason)
        return "payment_failed"

    def _schedule_compensation(self, order: Order, reason: str, error: str) -> None:
        if self.session.get(SagaCompensation, order.id) is None:
            self.session.add(SagaCompensation(order_id=order.id, reason=reason, last_error=error))
            self.session.commit()

    # ------------------------------------------------------------ clients en ligne (rôle customer)
    def own_customer(self, user_id: str) -> Customer | None:
        return self.repo.customer_by_user(int(user_id))

    def save_profile(self, user_id: str, name: str, city: str | None, country: str) -> Customer:
        """Crée ou met à jour la fiche liée au compte. Pas d'email : il reste dans le service Auth."""
        customer = self.own_customer(user_id)
        if customer is None:
            customer = Customer(user_id=int(user_id))
            self.repo.add(customer)
        customer.name, customer.city, customer.country = name.strip(), (city or "").strip() or None, country
        try:
            self.session.commit()
        except IntegrityError:  # deux créations simultanées pour le même compte
            self.session.rollback()
            raise Conflict("PROFILE_EXISTS", "La fiche client existe déjà, réessayez")
        log.info("fiche client enregistrée", extra={"customer_id": customer.id, "user": user_id})
        return customer

    # ------------------------------------------------------------ lecture / suivi
    def get(self, order_id: int) -> Order:
        order = self.repo.order(order_id)
        if not order:
            raise NotFound(f"Commande {order_id} introuvable")
        return order

    def product_names(self, order: Order) -> dict[int, str]:
        """Pas de jointure entre services : le nom vient de l'API Catalogue (best effort)."""
        try:
            products = catalog.products([i.product_id for i in order.items], self.trace_id)
            return {pid: p["name"] for pid, p in products.items()}
        except ApiError:
            return {}

    def update_status(self, order_id: int, new_status: str, user: str) -> Order:
        order = self.repo.order(order_id, for_update=True)
        if not order:
            raise NotFound(f"Commande {order_id} introuvable")
        if new_status not in TRANSITIONS.get(order.status, set()):
            self.session.rollback()
            raise Conflict("INVALID_TRANSITION", f"Impossible de passer de {order.status} à {new_status}")
        order.status = new_status
        publish_order_event(self.session, order, "order_status_changed")
        self.session.commit()
        log.info("statut commande", extra={"order_id": order_id, "status": new_status, "user": user})
        return order

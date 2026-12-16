"""Service Paiement — port 8003. Contrat : contracts/openapi/payment.v1.yaml

Paiement simulé, comme le mode test d'un prestataire (Stripe) : le résultat dépend du NUMÉRO DE CARTE, jamais du
montant (ADR-012). Les cartes de test sont dans payments.test_cards (migration 017) : acceptée, fonds insuffisants,
signalée volée (que Spark traite comme une fraude). Un numéro absent de la liste est refusé (CARD_UNKNOWN).
Le numéro n'est ni enregistré ni journalisé : il est comparé par son empreinte SHA-256, seuls les 4 derniers chiffres
sont gardés (card_last4). Sans numéro (comptes techniques : simulateur, tests), le paiement est accepté.
Idempotence garantie par la contrainte UNIQUE (idempotency_key) en base : même si deux
requêtes identiques arrivent en même temps, une seule ligne est créée.

Échéance (en-tête X-Request-Deadline, secondes epoch) : une demande traitée après son échéance est refusée sans rien
écrire. Le job de réconciliation du service Commandes attend plus longtemps que cette échéance avant de conclure
« aucun paiement » : aucun paiement ne peut donc apparaître après sa décision (cause de la commande 402010).
Remboursement : POST /v1/payments/{id}/refund (admin), d'un paiement réussi, daté et motivé.
"""
import logging
import time
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import BigInteger, CHAR, DateTime, Integer, Text, Uuid, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from market_common import cards
from market_common.app import create_app
from market_common.config import env, pg_url
from market_common.db import make_session_factory, session_dependency
from market_common.errors import ApiError, Conflict, NotFound
from market_common.security import Principal, require_callers, require_roles

log = logging.getLogger("payments")
# Résultat prévu d'une carte de test (payments.test_cards.outcome) → (statut, motif du refus).
OUTCOMES: dict[str, tuple[str, str | None]] = {
    "succeeded": ("succeeded", None),
    "insufficient_funds": ("failed", "CARD_DECLINED_INSUFFICIENT_FUNDS"),
    "stolen": ("failed", "CARD_REPORTED_STOLEN"),
}
# Démo de panne UNIQUEMENT (0 = désactivé, valeur par défaut) : le paiement est enregistré, puis la réponse
# attend N secondes → le service Commandes abandonne (timeout) sans savoir si le client a payé.
# Utilisé par scripts/demo_payment_uncertain.py, qui relance le service avec cette variable.
CHAOS_DELAY_S = float(env("PAYMENT_CHAOS_DELAY_S", "0"))


# ---------------------------------------------------------------- modèle
class Base(DeclarativeBase):
    pass


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = {"schema": "payments"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(BigInteger)
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(CHAR(3))
    status: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refund_reason: Mapped[str | None] = mapped_column(Text)
    card_last4: Mapped[str | None] = mapped_column(CHAR(4))


class TestCard(Base):
    """Carte de test (lecture seule) : empreinte du numéro, 4 derniers chiffres, résultat prévu."""
    __tablename__ = "test_cards"
    __table_args__ = {"schema": "payments"}

    card_sha256: Mapped[str] = mapped_column(CHAR(64), primary_key=True)
    last4: Mapped[str] = mapped_column(CHAR(4))
    outcome: Mapped[str] = mapped_column(Text)


# ---------------------------------------------------------------- schémas
class PaymentCreate(BaseModel):
    order_id: int = Field(ge=1)
    amount_cents: int = Field(ge=1)
    currency: Literal["TND", "EUR"]
    card_number: str | None = Field(default=None, repr=False, description="Numéro tapé par le client, jamais enregistré")

    @field_validator("card_number")
    @classmethod
    def _card(cls, v: str | None) -> str | None:
        return None if v is None else cards.check(v)


class PaymentOut(BaseModel):
    id: int
    order_id: int
    amount_cents: int
    currency: str
    status: Literal["pending", "succeeded", "failed", "refunded"]
    failure_reason: str | None
    created_at: datetime
    refunded_at: datetime | None = None
    refund_reason: str | None = None
    card_last4: str | None = None


class RefundRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=500, description="Motif, gardé pour l'audit")


# ---------------------------------------------------------------- service
class PaymentService:
    def __init__(self, session: Session):
        self.session = session

    def decide(self, card_number: str | None) -> tuple[str, str | None]:
        """Réponse de la banque simulée : elle dépend de la carte, jamais du montant (une commande de 500 € est normale)."""
        if card_number is None:
            return "succeeded", None  # compte technique sans carte (simulateur, tests)
        card = self.session.get(TestCard, cards.sha256(card_number))
        if card is None:
            return "failed", "CARD_UNKNOWN"  # mode test : seule une carte de la liste est connue
        return OUTCOMES[card.outcome]

    def by_key(self, key: uuid.UUID) -> Payment | None:
        return self.session.scalar(select(Payment).where(Payment.idempotency_key == key))

    def pay(self, body: PaymentCreate, key: uuid.UUID, deadline: float | None = None) -> tuple[Payment, bool]:
        """Renvoie (paiement, créé_maintenant). Un rejeu d'une demande déjà traitée renvoie le paiement même après
        l'échéance : il existait avant. Une NOUVELLE demande traitée après son échéance est refusée sans écriture."""
        existing = self.by_key(key)
        if existing:
            return existing, False
        if deadline is not None and time.time() > deadline:
            # Demande restée en attente (service saturé) : l'appelant a abandonné et peut déjà avoir conclu
            # « pas de paiement ». Encaisser maintenant débiterait le client d'une commande annulée.
            log.warning("demande de paiement expirée, refusée", extra={"order_id": body.order_id, "late_s": round(time.time() - deadline, 2)})
            raise ApiError(409, "DEADLINE_EXCEEDED", "Échéance de la demande dépassée : paiement non effectué")
        status, reason = self.decide(body.card_number)
        payment = Payment(
            order_id=body.order_id,
            amount_cents=body.amount_cents,
            currency=body.currency,
            status=status,
            failure_reason=reason,
            idempotency_key=key,
            card_last4=cards.last4(body.card_number) if body.card_number else None,
        )
        self.session.add(payment)
        try:
            self.session.commit()
        except IntegrityError:  # requête jumelle arrivée en même temps
            self.session.rollback()
            return self.by_key(key), False
        log.info("paiement", extra={"order_id": body.order_id, "status": status, "amount_cents": body.amount_cents,
                                    "card_last4": payment.card_last4, "failure_reason": reason})
        return payment, True

    def refund(self, payment_id: int, reason: str, user: str) -> Payment:
        """Rembourse un paiement réussi. Idempotent : un paiement déjà remboursé est renvoyé tel quel."""
        payment = self.session.scalar(select(Payment).where(Payment.id == payment_id).with_for_update())
        if not payment:
            raise NotFound(f"Paiement {payment_id} introuvable")
        if payment.status == "refunded":
            return payment
        if payment.status != "succeeded":
            raise Conflict("PAYMENT_NOT_REFUNDABLE", f"Paiement {payment_id} au statut {payment.status} : rien à rembourser")
        payment.status, payment.refunded_at, payment.refund_reason = "refunded", func.now(), reason
        self.session.commit()
        self.session.refresh(payment)
        log.warning("paiement remboursé", extra={"payment_id": payment_id, "order_id": payment.order_id,
                                                 "amount_cents": payment.amount_cents, "user": user, "reason": reason})
        return payment


# ---------------------------------------------------------------- API
SessionLocal = make_session_factory(pg_url("PAYMENTS_DB_USER", "PAYMENTS_DB_PASSWORD", "payments_svc"))
get_session = session_dependency(SessionLocal)

app = create_app("payment-service", "Made in Tunisia — Payment API", description="Paiement simulé TND/EUR")
router = APIRouter(prefix="/v1", tags=["payments"])


@router.post("/payments", response_model=PaymentOut, status_code=201)
def create_payment(
    body: PaymentCreate,
    response: Response,
    idempotency_key: uuid.UUID = Header(alias="Idempotency-Key"),
    # Encaisser pour une commande : le service Commandes seul (propriétaire des order_id et des montants), ou un
    # administrateur. Pas de clé étrangère vers orders : un autre compte technique ne peut pas inventer un order_id.
    _: Principal = Depends(require_callers("admin", services=("orders-svc",))),
    session: Session = Depends(get_session),
    deadline: float | None = Header(default=None, alias="X-Request-Deadline",
                                    description="Échéance (secondes epoch) : après, la demande est refusée sans rien écrire"),
):
    payment, created = PaymentService(session).pay(body, idempotency_key, deadline)
    if CHAOS_DELAY_S > 0:
        log.warning("démo de panne : réponse retardée", extra={"order_id": body.order_id, "delay_s": CHAOS_DELAY_S})
        time.sleep(CHAOS_DELAY_S)
    if not created:
        response.status_code = 200
    return payment


@router.get("/payments", response_model=PaymentOut)
def find_payment(
    idempotency_key: uuid.UUID = Query(description="Clé du POST /v1/payments : retrouve un paiement dont la réponse s'est perdue"),
    _: Principal = Depends(require_roles("admin", "service_account")),
    session: Session = Depends(get_session),
):
    """Lecture seule (jamais d'encaissement) : utilisée par le job de réconciliation du service Commandes."""
    payment = PaymentService(session).by_key(idempotency_key)
    if not payment:
        raise NotFound("Aucun paiement pour cette clé")
    return payment


@router.get("/payments/{payment_id}", response_model=PaymentOut)
def get_payment(payment_id: int, _: Principal = Depends(require_roles("admin", "service_account")), session: Session = Depends(get_session)):
    payment = session.get(Payment, payment_id)
    if not payment:
        raise NotFound(f"Paiement {payment_id} introuvable")
    return payment


@router.post("/payments/{payment_id}/refund", response_model=PaymentOut)
def refund_payment(
    payment_id: int,
    body: RefundRequest,
    user: Principal = Depends(require_roles("admin")),
    session: Session = Depends(get_session),
):
    """Rembourser un paiement réussi (admin) : client débité pour une commande en échec, signalé par le contrôle
    de cohérence de nuit. Idempotent. Le paiement n'est jamais effacé : statut refunded, date et motif."""
    return PaymentService(session).refund(payment_id, body.reason, user.user_id)


app.include_router(router)

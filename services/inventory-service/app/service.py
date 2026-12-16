"""Logique métier du stock : réserver (tout ou rien), rendre, confirmer — idempotent par order_id."""
from __future__ import annotations

import logging
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from market_common.config import env
from market_common.errors import ApiError, Conflict, NotFound
from market_common.events import TOPIC_STOCK, envelope
from market_common.outbox import add_event

from .models import Reservation, Stock
from .repository import InventoryRepository

log = logging.getLogger("inventory")
SATURATION_THRESHOLD = float(env("ALERT_SATURATION_PCT"))
OUTBOX = "inventory.outbox"


def publish_stock_event(session: Session, line: Stock, event_type: str, delta: int | None = None, order_id: int | None = None) -> None:
    """État complet de la ligne tel qu'il sera validé ; clé = warehouse_id (partitionnement par entrepôt).
    Écrit dans l'outbox, DANS la transaction en cours (à appeler juste avant le commit, ADR-010)."""
    add_event(
        session,
        OUTBOX,
        TOPIC_STOCK,
        line.warehouse_id,
        envelope(
            event_type,
            product_id=line.product_id,
            warehouse_id=line.warehouse_id,
            warehouse_name=line.warehouse.name,
            capacity_units=line.warehouse.capacity_units,
            quantity=line.quantity,
            reserved=line.reserved,
            low_threshold=line.low_threshold,
            delta=delta,
            order_id=order_id,
        ),
    )


class InventoryService:
    def __init__(self, session: Session):
        self.session = session
        self.repo = InventoryRepository(session)

    # ---------- lecture
    def product_stock(self, product_id: int) -> list[Stock]:
        lines = self.repo.stock_for_product(product_id)
        if not lines:
            raise NotFound(f"Aucun stock pour le produit {product_id}")
        return lines

    def warehouses(self) -> list[dict]:
        result = []
        for warehouse, used in self.repo.warehouses_with_usage():
            rate = round(100.0 * used / warehouse.capacity_units, 1) if warehouse.capacity_units else 0.0
            result.append(
                {
                    "id": warehouse.id,
                    "name": warehouse.name,
                    "city": warehouse.city,
                    "capacity_units": warehouse.capacity_units,
                    "used_units": used,
                    "fill_rate": rate,
                    "status": "near_saturation" if rate > SATURATION_THRESHOLD else "normal",
                }
            )
        return result

    # ---------- écriture simple
    # ---------- capacité des entrepôts
    def _check_capacity(self, warehouse, increase: int) -> None:
        """Refuse une HAUSSE qui ferait dépasser la capacité de l'entrepôt (entrepôt déjà verrouillé par l'appelant).
        Une baisse est toujours acceptée, même au-dessus de la capacité : c'est ce qui permet de revenir dessous."""
        if increase <= 0:
            return
        used = self.repo.warehouse_used(warehouse.id)
        if used + increase > warehouse.capacity_units:
            self.session.rollback()
            raise Conflict(
                "WAREHOUSE_CAPACITY_EXCEEDED",
                f"Entrepôt {warehouse.name} : {used} unités sur {warehouse.capacity_units}, "
                f"impossible d'en ajouter {increase} (place libre : {max(0, warehouse.capacity_units - used)})",
            )

    # ---------- écriture simple
    def create_stock(self, product_id: int, warehouse_id: int, quantity: int, low_threshold: int) -> Stock:
        warehouse = self.repo.lock_warehouses([warehouse_id]).get(warehouse_id)
        if not warehouse:
            raise NotFound(f"Entrepôt {warehouse_id} introuvable")
        self._check_capacity(warehouse, quantity)
        line = Stock(product_id=product_id, warehouse_id=warehouse_id, quantity=quantity, low_threshold=low_threshold)
        self.repo.add(line)
        try:
            self.session.flush()  # le doublon (produit, entrepôt) est détecté ici, avant d'écrire l'événement
        except IntegrityError:
            self.session.rollback()
            raise Conflict("STOCK_EXISTS", "Ce produit a déjà du stock dans cet entrepôt")
        self.session.refresh(line)
        publish_stock_event(self.session, line, "stock_created", delta=quantity)
        self.session.commit()
        return line

    def delete_product_stock(self, product_id: int) -> int:
        """Supprime les lignes de stock d'un produit supprimé du catalogue (jamais commandé). Idempotent : 0 ligne
        si déjà fait. Refus si une réservation, quel que soit son état, désigne ce produit : il a été commandé, on
        l'archive et on garde son stock (et la clé étrangère reservations → stock l'interdirait de toute façon)."""
        lines = self.repo.stock_for_product(product_id)
        if self.session.scalar(select(func.count()).select_from(Reservation).where(Reservation.product_id == product_id)):
            raise Conflict("PRODUCT_HAS_RESERVATIONS", f"Le produit {product_id} a des réservations : archivez-le, ne le supprimez pas")
        for line in lines:
            delta = -line.quantity
            line.quantity = 0
            # Pas de nouveau type d'événement : « stock à 0 » garde le contrat stock_event et l'état vu par Spark juste.
            publish_stock_event(self.session, line, "stock_adjusted", delta=delta)
            self.session.delete(line)
        self.session.commit()
        log.info("stock du produit supprimé", extra={"product_id": product_id, "lines": len(lines)})
        return len(lines)

    def publish_snapshot(self) -> int:
        """Republie l'état de toutes les lignes (resynchronisation du Data Lake / du flux)."""
        lines = self.repo.list_stock()
        for line in lines:
            publish_stock_event(self.session, line, "stock_snapshot")
        self.session.commit()
        return len(lines)

    def set_quantity(self, product_id: int, warehouse_id: int, quantity: int, user: str) -> Stock:
        warehouse = self.repo.lock_warehouses([warehouse_id]).get(warehouse_id)  # entrepôt puis ligne : ordre fixe
        line = self.repo.stock_line(product_id, warehouse_id, for_update=True) if warehouse else None
        if not line:
            raise NotFound(f"Pas de stock pour le produit {product_id} dans l'entrepôt {warehouse_id}")
        if quantity < line.reserved:
            raise Conflict("BELOW_RESERVED", f"Quantité inférieure au stock déjà réservé ({line.reserved})")
        self._check_capacity(warehouse, quantity - line.quantity)
        old = line.quantity
        line.quantity = quantity
        delta = quantity - old
        publish_stock_event(self.session, line, "delivery_received" if delta > 0 else "stock_adjusted", delta=delta)
        self.session.commit()
        log.info("inventaire corrigé", extra={"product_id": product_id, "warehouse_id": warehouse_id, "from": old, "to": quantity, "user": user})
        return line

    def transfer(self, product_id: int, from_id: int, to_id: int, quantity: int, user: str) -> tuple[Stock, Stock]:
        """Déplace des unités d'un entrepôt à un autre, en UNE transaction : rien n'est perdu ni compté deux fois.
        Seules les unités disponibles (non réservées) partent ; la capacité de l'entrepôt d'arrivée est vérifiée."""
        if from_id == to_id:
            raise ApiError(400, "SAME_WAREHOUSE", "Entrepôts de départ et d'arrivée identiques")
        warehouses = self.repo.lock_warehouses([from_id, to_id])
        missing = [w for w in (from_id, to_id) if w not in warehouses]
        if missing:
            raise NotFound(f"Entrepôt {missing[0]} introuvable")
        source = self.repo.stock_line(product_id, from_id, for_update=True)
        if not source:
            raise NotFound(f"Pas de stock pour le produit {product_id} dans l'entrepôt {from_id}")
        if source.available < quantity:
            self.session.rollback()
            raise Conflict("INSUFFICIENT_STOCK", f"Disponible à {warehouses[from_id].name} : {source.available}, demandé {quantity}")
        self._check_capacity(warehouses[to_id], quantity)
        destination = self.repo.stock_line(product_id, to_id, for_update=True)
        if not destination:
            destination = Stock(product_id=product_id, warehouse_id=to_id, quantity=0, low_threshold=source.low_threshold)
            self.repo.add(destination)
            self.session.flush()
            self.session.refresh(destination)
        source.quantity -= quantity
        destination.quantity += quantity
        # Types d'événement existants (contrat stock_event inchangé) : sortie d'un côté, entrée de l'autre.
        publish_stock_event(self.session, source, "stock_adjusted", delta=-quantity)
        publish_stock_event(self.session, destination, "delivery_received", delta=quantity)
        self.session.commit()
        log.info("transfert de stock", extra={"product_id": product_id, "from": from_id, "to": to_id, "quantity": quantity, "user": user})
        return source, destination

    # ---------- Saga
    def reserve(self, order_id: int, items: list[tuple[int, int]]) -> str:
        existing = self.repo.reservations_for_order(order_id)
        if existing:
            return existing[0].status  # idempotence : déjà traité pour cette commande

        wanted: dict[int, int] = defaultdict(int)
        for product_id, quantity in items:
            wanted[product_id] += quantity

        lines_by_product: dict[int, list[Stock]] = defaultdict(list)
        for line in self.repo.lock_stock_for_products(sorted(wanted)):
            lines_by_product[line.product_id].append(line)

        unknown = sorted(p for p in wanted if p not in lines_by_product)
        if unknown:
            # Aucune ligne de stock : produit inconnu ou jamais stocké. 404 et non 409 « stock insuffisant » : ce n'est
            # pas une rupture, l'identifiant ne correspond à rien ici. Rien n'est réservé (tout ou rien).
            self.session.rollback()
            raise ApiError(404, "PRODUCT_NOT_FOUND", f"Aucun stock pour le(s) produit(s) {', '.join(map(str, unknown))}")

        allocations: list[tuple[Stock, int]] = []
        for product_id, quantity in wanted.items():
            lines = sorted(lines_by_product.get(product_id, []), key=lambda s: s.available, reverse=True)
            available = sum(s.available for s in lines)
            if available < quantity:
                self.session.rollback()
                raise Conflict(
                    "INSUFFICIENT_STOCK",
                    f"Stock insuffisant pour le produit {product_id} (demandé {quantity}, disponible {available})",
                )
            remaining = quantity
            for line in lines:
                take = min(line.available, remaining)
                if take > 0:
                    allocations.append((line, take))
                    remaining -= take
                if remaining == 0:
                    break

        for line, take in allocations:
            line.reserved += take
            self.repo.add(Reservation(order_id=order_id, product_id=line.product_id, warehouse_id=line.warehouse_id, quantity=take))
        try:
            self.session.flush()  # conflit éventuel détecté avant d'écrire les événements
            for line, take in allocations:
                publish_stock_event(self.session, line, "stock_reserved", delta=-take, order_id=order_id)
            self.session.commit()
        except IntegrityError:  # même order_id réservé en parallèle : rien n'est écrit, ni réservation ni événement
            self.session.rollback()
            return self.repo.reservations_for_order(order_id)[0].status
        log.info("stock réservé", extra={"order_id": order_id, "lines": len(allocations)})
        return "reserved"

    def _finish(self, order_id: int, target: str) -> str:
        reservations = self.repo.reservations_for_order(order_id, for_update=True)
        if not reservations:
            raise NotFound(f"Aucune réservation pour la commande {order_id}")
        current = reservations[0].status
        if current == target:
            self.session.rollback()
            return current  # idempotence
        if current != "reserved":
            self.session.rollback()
            raise Conflict("INVALID_TRANSITION", f"Réservation déjà {current}")
        touched = []
        for r in reservations:
            line = self.repo.stock_line(r.product_id, r.warehouse_id, for_update=True)
            line.reserved -= r.quantity
            if target == "committed":
                line.quantity -= r.quantity  # la pièce quitte réellement l'entrepôt
            r.status = target
            touched.append((line, r.quantity))
        event_type = "delivery_dispatched" if target == "committed" else "stock_released"
        for line, qty in touched:
            publish_stock_event(self.session, line, event_type, delta=-qty if target == "committed" else qty, order_id=order_id)
        self.session.commit()
        log.info(f"réservation {target}", extra={"order_id": order_id})
        return target

    def release(self, order_id: int) -> str:
        """Compensation Saga : rend le stock réservé."""
        return self._finish(order_id, "released")

    def commit(self, order_id: int) -> str:
        """Paiement réussi : le stock réservé est définitivement retiré."""
        return self._finish(order_id, "committed")


def to_line_out(line: Stock) -> dict:
    return {
        "product_id": line.product_id,
        "warehouse_id": line.warehouse_id,
        "warehouse_name": line.warehouse.name,
        "quantity": line.quantity,
        "reserved": line.reserved,
        "available": line.available,
        "low_threshold": line.low_threshold,
        "updated_at": line.updated_at,
    }

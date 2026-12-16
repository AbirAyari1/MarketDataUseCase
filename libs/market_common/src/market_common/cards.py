"""Numéros de carte : normalisation, clé de Luhn, empreinte, masque (ADR-012).

Un numéro de carte est une donnée sensible (PCI DSS) : la plateforme ne l'enregistre ni ne le journalise jamais.
Le service Paiement le compare à la liste des cartes de test par son empreinte SHA-256 et ne garde que les 4
derniers chiffres. Ici, aucune fonction ne renvoie le numéro complet ailleurs qu'à l'appelant.
"""
from __future__ import annotations

import hashlib
import re

_DIGITS = re.compile(r"^\d{12,19}$")


def normalize(number: str) -> str:
    """Retire espaces et tirets (« 4242 4242 4242 4242 » → « 4242424242424242 »)."""
    return re.sub(r"[\s-]", "", number or "")


def luhn_valid(number: str) -> bool:
    """Clé de Luhn : détecte une faute de frappe avant d'interroger la banque."""
    if not _DIGITS.match(number):
        return False
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def check(number: str) -> str:
    """Numéro normalisé, ou ValueError (message sans le numéro : il finirait dans les journaux d'erreur)."""
    n = normalize(number)
    if not _DIGITS.match(n):
        raise ValueError("numéro de carte : 12 à 19 chiffres attendus")
    if not luhn_valid(n):
        raise ValueError("numéro de carte invalide (clé de contrôle)")
    return n


def sha256(number: str) -> str:
    return hashlib.sha256(number.encode()).hexdigest()


def last4(number: str) -> str:
    return number[-4:]

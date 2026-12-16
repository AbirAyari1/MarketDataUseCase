"""Numéros de carte (ADR-012) : clé de Luhn, normalisation, et aucun numéro dans les messages d'erreur."""
import pytest

from market_common import cards


@pytest.mark.parametrize("number", ["4242424242424242", "4000000000009995", "4000000000009979"])
def test_cartes_de_test_valides(number):
    assert cards.luhn_valid(number)


@pytest.mark.parametrize("number", ["4242424242424241", "1234567812345678"])
def test_faute_de_frappe_detectee(number):
    assert not cards.luhn_valid(number)


@pytest.mark.parametrize("number", ["", "abcd", "42424242", "4" * 20])
def test_longueur_ou_caracteres_invalides(number):
    assert not cards.luhn_valid(number)


def test_normalise_espaces_et_tirets():
    assert cards.check("4242 4242-4242 4242") == "4242424242424242"


@pytest.mark.parametrize("number", ["4242 4242 4242 4241", "12-34"])
def test_erreur_sans_le_numero(number):
    """Le message finirait dans les journaux : il ne doit jamais contenir le numéro (PCI DSS)."""
    with pytest.raises(ValueError) as err:
        cards.check(number)
    assert cards.normalize(number) not in str(err.value)
    assert "4242" not in str(err.value)


def test_empreinte_et_quatre_derniers_chiffres():
    n = "4242424242424242"
    assert len(cards.sha256(n)) == 64 and n not in cards.sha256(n)
    assert cards.last4(n) == "4242"

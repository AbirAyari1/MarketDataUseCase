"""Circuit breaker du client HTTP commun (ADR-006) : fermé → ouvert après 3 échecs → demi-ouvert → fermé."""
import pytest

from market_common import resilience
from market_common.resilience import CLOSED, HALF_OPEN, OPEN, CircuitBreaker, CircuitOpenError


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(resilience.time, "monotonic", c)
    return c


def breaker():
    return CircuitBreaker("test", "service-cible", failure_threshold=3, reset_timeout=15.0)


def test_reste_ferme_sous_le_seuil(clock):
    b = breaker()
    b.on_failure()
    b.on_failure()
    assert b.state == CLOSED
    b.before_call()  # ne lève rien


def test_s_ouvre_au_troisieme_echec_et_coupe_les_appels(clock):
    b = breaker()
    for _ in range(3):
        b.on_failure()
    assert b.state == OPEN
    with pytest.raises(CircuitOpenError):
        b.before_call()


def test_un_succes_remet_le_compteur_a_zero(clock):
    b = breaker()
    b.on_failure()
    b.on_failure()
    b.on_success()
    b.on_failure()
    b.on_failure()
    assert b.state == CLOSED


def test_demi_ouvert_apres_le_delai_puis_referme_sur_succes(clock):
    b = breaker()
    for _ in range(3):
        b.on_failure()
    clock.now += 14.9
    assert b.state == OPEN
    clock.now += 0.2
    assert b.state == HALF_OPEN
    b.before_call()  # l'appel d'essai passe
    b.on_success()
    assert b.state == CLOSED


def test_echec_de_l_appel_d_essai_rouvre_aussitot(clock):
    b = breaker()
    for _ in range(3):
        b.on_failure()
    clock.now += 15
    assert b.state == HALF_OPEN
    b.on_failure()  # un seul échec suffit en demi-ouvert
    assert b.state == OPEN

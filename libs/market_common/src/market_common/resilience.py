"""Client HTTP résilient entre services : timeout, retry, circuit breaker, bulkhead.

- timeout   : on n'attend jamais plus de `timeout` secondes une réponse.
- retry     : on réessaie (avec attente croissante) seulement les appels sans effet de bord
              ou protégés par une clé d'idempotence, et seulement sur erreur réseau / 5xx.
- circuit breaker : après `failure_threshold` échecs consécutifs, le circuit s'ouvre et on
              échoue tout de suite pendant `reset_timeout` secondes, puis on laisse passer
              un appel d'essai (half-open).
- bulkhead  : au plus `max_concurrent` appels simultanés vers un même service ; au-delà on
              refuse au lieu de bloquer tous les threads du service appelant.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

import httpx
from prometheus_client import Counter, Gauge

from .errors import ServiceUnavailable

log = logging.getLogger("resilience")

BREAKER_STATE = Gauge(
    "circuit_breaker_state", "État du circuit breaker (0=fermé, 1=semi-ouvert, 2=ouvert)", ["caller", "target"]
)
CLIENT_CALLS = Counter(
    "outbound_calls_total", "Appels sortants vers un autre service", ["caller", "target", "outcome"]
)

CLOSED, HALF_OPEN, OPEN = "closed", "half_open", "open"
_STATE_VALUE = {CLOSED: 0, HALF_OPEN: 1, OPEN: 2}


class CircuitOpenError(Exception):
    pass


class CircuitBreaker:
    def __init__(self, caller: str, target: str, failure_threshold: int = 3, reset_timeout: float = 15.0):
        self.caller, self.target = caller, target
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._lock = threading.Lock()
        self._publish()

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == OPEN and time.monotonic() - self._opened_at >= self.reset_timeout:
                self._set(HALF_OPEN)
            return self._state

    def before_call(self) -> None:
        if self.state == OPEN:
            raise CircuitOpenError(f"circuit ouvert vers {self.target}")

    def on_success(self) -> None:
        with self._lock:
            self._failures = 0
            if self._state != CLOSED:
                self._set(CLOSED)

    def on_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == HALF_OPEN or self._failures >= self.failure_threshold:
                self._opened_at = time.monotonic()
                self._set(OPEN)

    def _set(self, state: str) -> None:
        if state != self._state:
            log.warning("circuit breaker", extra={"target": self.target, "from": self._state, "to": state})
        self._state = state
        self._publish()

    def _publish(self) -> None:
        BREAKER_STATE.labels(self.caller, self.target).set(_STATE_VALUE[self._state])


class ResilientClient:
    def __init__(
        self,
        caller: str,
        target: str,
        base_url: str,
        token_provider: Callable[[], str] | None = None,
        timeout: float = 2.0,
        retries: int = 2,
        max_concurrent: int = 10,
        breaker: CircuitBreaker | None = None,
    ):
        self.caller, self.target = caller, target
        self.retries = retries
        self.token_provider = token_provider
        self.breaker = breaker or CircuitBreaker(caller, target)
        self._bulkhead = threading.BoundedSemaphore(max_concurrent)
        self._http = httpx.Client(base_url=base_url, timeout=timeout)

    def request(
        self,
        method: str,
        path: str,
        *,
        retryable: bool | None = None,
        headers: dict[str, str] | None = None,
        trace_id: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Renvoie la réponse (y compris 4xx, qui sont des réponses métier). Lève ServiceUnavailable sinon."""
        if retryable is None:
            retryable = method.upper() in ("GET", "PUT", "DELETE") or bool(headers and "Idempotency-Key" in headers)
        attempts = 1 + (self.retries if retryable else 0)

        try:
            self.breaker.before_call()
        except CircuitOpenError:
            CLIENT_CALLS.labels(self.caller, self.target, "circuit_open").inc()
            raise ServiceUnavailable(self.target, f"Circuit ouvert vers {self.target} : appel non tenté")

        if not self._bulkhead.acquire(timeout=0.5):
            CLIENT_CALLS.labels(self.caller, self.target, "bulkhead_full").inc()
            raise ServiceUnavailable(self.target, f"Trop d'appels simultanés vers {self.target}")
        try:
            all_headers = dict(headers or {})
            if self.token_provider:
                all_headers["Authorization"] = f"Bearer {self.token_provider()}"
            if trace_id:
                all_headers["X-Request-Id"] = trace_id
            last_error: str = ""
            maybe_processed = False  # vrai dès qu'un essai a pu atteindre le service (issue incertaine)
            for attempt in range(1, attempts + 1):
                try:
                    response = self._http.request(method, path, headers=all_headers, **kwargs)
                    if response.status_code < 500:
                        self.breaker.on_success()
                        CLIENT_CALLS.labels(self.caller, self.target, "ok").inc()
                        return response
                    last_error = f"HTTP {response.status_code}"
                    maybe_processed = True
                except httpx.TransportError as exc:  # connexion refusée, timeout...
                    last_error = type(exc).__name__
                    # Échec de connexion : la requête n'est pas partie. Sinon (timeout de lecture...), elle a pu être traitée.
                    if not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                        maybe_processed = True
                self.breaker.on_failure()
                CLIENT_CALLS.labels(self.caller, self.target, "error").inc()
                if attempt < attempts and self.breaker.state != OPEN:
                    time.sleep(0.2 * 2 ** (attempt - 1))
                else:
                    break
            log.error("appel en échec", extra={"target": self.target, "path": path, "error": last_error})
            raise ServiceUnavailable(self.target, f"{self.target} indisponible ({last_error})", maybe_processed=maybe_processed)
        finally:
            self._bulkhead.release()


class ServiceTokenProvider:
    """Obtient et met en cache le JWT du compte technique d'un service (clé d'API → JWT)."""

    def __init__(self, auth_url: str, api_key: str):
        self._auth_url = auth_url
        self._api_key = api_key
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            if self._token is None or time.time() > self._expires_at - 60:
                try:
                    response = httpx.post(
                        f"{self._auth_url}/v1/auth/service-token", headers={"X-API-Key": self._api_key}, timeout=3.0
                    )
                    if response.status_code != 200:
                        raise ServiceUnavailable("auth", "Impossible d'obtenir un jeton de service")
                    body = response.json()
                    self._token = body["access_token"]
                    self._expires_at = time.time() + body["expires_in"]
                except (httpx.HTTPError, ServiceUnavailable) as exc:
                    # Renouvellement anticipé raté (auth lent ou arrêté) : l'ancien jeton sert jusqu'à son expiration.
                    if self._token is not None and time.time() < self._expires_at - 5:
                        log.warning("renouvellement du jeton de service en échec, ancien jeton conservé",
                                    extra={"error": type(exc).__name__})
                        return self._token
                    if isinstance(exc, ServiceUnavailable):
                        raise
                    raise ServiceUnavailable("auth", f"auth indisponible ({type(exc).__name__})") from exc
            return self._token

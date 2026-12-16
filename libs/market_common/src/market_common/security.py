"""Contrôle JWT + RBAC réutilisable : `Depends(require_roles("analyst", "admin"))`.

- Jeton absent, mal signé ou expiré → 401.
- Jeton valide mais rôle absent de la liste autorisée → 403.
Chaque refus est écrit dans les logs (date, utilisateur, action) pour la soutenance.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import env

log = logging.getLogger("security")
_bearer = HTTPBearer(auto_error=False)

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "made-in-tunisia-auth"


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: frozenset[str]
    token: str
    service: str | None = None  # nom du compte technique (claim svc), None pour une personne

    def has_any(self, *roles: str) -> bool:
        return bool(self.roles.intersection(roles))


def decode_token(token: str, expected_type: str = "access") -> dict:
    claims = jwt.decode(
        token,
        env("JWT_SECRET"),
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["sub", "exp", "iat", "roles"]},
    )
    if claims.get("typ") != expected_type:
        raise jwt.InvalidTokenError("type de jeton inattendu")
    return claims


def _deny(request: Request, status: int, reason: str, user: str | None = None) -> HTTPException:
    log.warning(
        "accès refusé",
        extra={"status": status, "reason": reason, "user": user, "action": f"{request.method} {request.url.path}"},
    )
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return HTTPException(status_code=status, detail=reason, headers=headers)


def current_principal(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _deny(request, 401, "Jeton absent")
    try:
        claims = decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise _deny(request, 401, "Jeton expiré")
    except jwt.InvalidTokenError:
        raise _deny(request, 401, "Jeton invalide")
    principal = Principal(
        user_id=str(claims["sub"]), roles=frozenset(claims["roles"]), token=credentials.credentials, service=claims.get("svc")
    )
    request.state.user_id = principal.user_id
    return principal


def require_roles(*allowed: str):
    """Dépendance FastAPI : autorise seulement les rôles listés (moindre privilège, refus par défaut)."""

    def _check(request: Request, principal: Principal = Depends(current_principal)) -> Principal:
        if not principal.has_any(*allowed):
            raise _deny(request, 403, f"Rôle insuffisant (requis : {', '.join(allowed)})", principal.user_id)
        return principal

    return _check


def require_callers(*roles: str, services: tuple[str, ...] = ()):
    """Dépendance FastAPI : rôles de personnes autorisés + comptes techniques autorisés NOMMÉMENT.

    Pas de clé étrangère entre services : un order_id ou un product_id n'est garanti que par le service qui le
    possède. Les routes qui agissent sur une commande n'acceptent donc, côté machines, que le service Commandes
    (services=("orders-svc",)), et non n'importe quel compte service_account.
    """

    def _check(request: Request, principal: Principal = Depends(current_principal)) -> Principal:
        if principal.has_any(*roles):
            return principal
        if principal.has_any("service_account") and principal.service in services:
            return principal
        allowed = ", ".join([*roles, *services])
        raise _deny(request, 403, f"Appelant non autorisé (requis : {allowed})", principal.service or principal.user_id)

    return _check


def check_roles(principal: Principal | None, *allowed: str) -> None:
    """Variante sans FastAPI (résolveurs GraphQL) : lève PermissionError ou LookupError."""
    if principal is None:
        raise LookupError("UNAUTHENTICATED")
    if not principal.has_any(*allowed):
        log.warning("accès refusé", extra={"status": 403, "user": principal.user_id, "reason": f"requis : {allowed}"})
        raise PermissionError("FORBIDDEN")

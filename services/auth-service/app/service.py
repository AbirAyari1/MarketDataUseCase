"""Logique d'authentification : mots de passe bcrypt, JWT signés, comptes techniques."""
from __future__ import annotations

import logging
import time
import uuid

import bcrypt
import jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from market_common.config import env, env_int
from market_common.errors import ApiError, Conflict
from market_common.security import JWT_ALGORITHM, JWT_ISSUER, decode_token

from .models import Role, User
from .repository import AuthRepository

log = logging.getLogger("auth")

ACCESS_MINUTES = env_int("JWT_EXPIRES_MINUTES", 15)
REFRESH_HOURS = env_int("JWT_REFRESH_HOURS", 8)
SERVICE_DOMAIN = "services.internal"
# Hash bcrypt factice : on compare même quand l'email n'existe pas, pour ne pas révéler
# par le temps de réponse quels emails sont inscrits.
_DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt()).decode()


def hash_secret(secret: str) -> str:
    return bcrypt.hashpw(secret.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_secret(secret: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(secret.encode(), hashed.encode())
    except ValueError:
        return False


def _unauthorized(message: str = "Identifiants invalides") -> ApiError:
    return ApiError(401, "UNAUTHENTICATED", message)


def _sign(user: User, typ: str, lifetime_s: int) -> str:
    now = int(time.time())
    claims = {
        "iss": JWT_ISSUER,
        "sub": str(user.id),
        "roles": user.role_names,  # pas d'email ni de donnée personnelle : un JWT est lisible
        "typ": typ,
        "iat": now,
        "exp": now + lifetime_s,
        "jti": uuid.uuid4().hex,
    }
    if user.is_service:
        # Nom du compte technique (ex. orders-svc) : un service peut n'accepter qu'un appelant précis, par exemple
        # seul le service Commandes, propriétaire des order_id, peut réserver du stock ou créer un paiement.
        claims["svc"] = user.email.partition("@")[0]
    return jwt.encode(claims, env("JWT_SECRET"), algorithm=JWT_ALGORITHM)


class AuthService:
    def __init__(self, session: Session):
        self.session = session
        self.repo = AuthRepository(session)

    def _tokens(self, user: User, with_refresh: bool = True) -> dict:
        return {
            "access_token": _sign(user, "access", ACCESS_MINUTES * 60),
            "refresh_token": _sign(user, "refresh", REFRESH_HOURS * 3600) if with_refresh else None,
            "token_type": "Bearer",
            "expires_in": ACCESS_MINUTES * 60,
        }

    def login(self, email: str, password: str) -> dict:
        user = self.repo.user_by_email(email)
        ok = verify_secret(password, user.password_hash if user else _DUMMY_HASH)
        if not user or not ok or not user.is_active or user.is_service:
            log.warning("échec de connexion", extra={"email_domain": email.split("@")[-1]})
            raise _unauthorized()
        log.info("connexion", extra={"user": user.id, "roles": user.role_names})
        return self._tokens(user)

    def refresh(self, refresh_token: str) -> dict:
        try:
            claims = decode_token(refresh_token, expected_type="refresh")
        except jwt.InvalidTokenError:
            raise _unauthorized("Jeton de renouvellement invalide ou expiré")
        user = self.repo.user_by_id(int(claims["sub"]))
        if not user or not user.is_active:
            raise _unauthorized("Compte désactivé")
        return self._tokens(user)  # les rôles sont relus : un rôle retiré disparaît au renouvellement

    def service_token(self, api_key: str | None) -> dict:
        """Clé d'API au format '<compte>.<secret>' (ex. orders-svc.xxxx) → JWT court du compte technique."""
        if not api_key or "." not in api_key:
            raise _unauthorized("Clé d'API absente ou mal formée")
        account, _, _secret = api_key.partition(".")
        user = self.repo.user_by_email(f"{account}@{SERVICE_DOMAIN}")
        if not user or not user.is_service or not user.is_active or not user.api_key_hash:
            raise _unauthorized("Clé d'API invalide")
        if not verify_secret(api_key, user.api_key_hash):
            raise _unauthorized("Clé d'API invalide")
        return self._tokens(user, with_refresh=False)

    def register_customer(self, email: str, password: str) -> dict:
        """Inscription libre d'un client : le rôle est imposé (customer), jamais choisi par l'appelant."""
        user = self.create_user(email, password, ["customer"], admin_id=None)
        return self._tokens(user)

    def create_user(self, email: str, password: str, roles: list[str], admin_id: str | None) -> User:
        if "customer" in roles and len(set(roles)) > 1:
            # Un compte client ne cumule pas de rôle interne : séparation boutique / équipe.
            raise ApiError(400, "INVALID_ROLES", "Le rôle customer ne se combine pas avec un rôle interne")
        found = self.repo.roles_by_names(roles)
        if len(found) != len(set(roles)):
            raise ApiError(400, "UNKNOWN_ROLE", "Un des rôles n'existe pas")
        user = User(email=email.lower(), password_hash=hash_secret(password), roles=found)
        self.repo.add(user)
        try:
            self.session.commit()
        except IntegrityError:
            self.session.rollback()
            raise Conflict("EMAIL_TAKEN", "Cet email est déjà utilisé")
        log.info("utilisateur créé", extra={"admin": admin_id or "inscription", "new_user": user.id, "roles": roles})
        return user

    def create_role(self, name: str, description: str | None, admin_id: str) -> Role:
        if self.repo.role_by_name(name):
            raise Conflict("ROLE_EXISTS", "Ce rôle existe déjà")
        role = Role(name=name, description=description)
        self.repo.add(role)
        self.session.commit()
        log.info("rôle créé", extra={"admin": admin_id, "role": name})
        return role

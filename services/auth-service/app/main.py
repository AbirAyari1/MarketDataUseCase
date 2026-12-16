"""Service Auth — port 8005. Contrat : contracts/openapi/auth.v1.yaml"""
import jwt
from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.orm import Session

from market_common.app import create_app
from market_common.config import pg_url
from market_common.db import make_session_factory, session_dependency
from market_common.errors import ApiError
from market_common.security import Principal, current_principal, decode_token, require_roles

from .schemas import LoginRequest, RefreshRequest, RegisterRequest, RoleCreate, RoleOut, TokenPair, UserCreate, UserOut
from .service import AuthService

SessionLocal = make_session_factory(pg_url("AUTH_DB_USER", "AUTH_DB_PASSWORD", "auth_svc"))
get_session = session_dependency(SessionLocal)

app = create_app("auth-service", "Made in Tunisia — Auth API", description="Login, JWT, rôles RBAC")
router = APIRouter(prefix="/v1")


def _svc(session: Session = Depends(get_session)) -> AuthService:
    return AuthService(session)


def _user_out(user) -> UserOut:
    return UserOut(id=user.id, email=user.email, roles=user.role_names, is_active=user.is_active)


@router.post("/auth/login", response_model=TokenPair, tags=["auth"])
def login(body: LoginRequest, svc: AuthService = Depends(_svc)):
    return svc.login(body.email, body.password)


@router.post("/auth/register", response_model=TokenPair, status_code=201, tags=["auth"])
def register(body: RegisterRequest, svc: AuthService = Depends(_svc)):
    """Création d'un compte client (rôle customer imposé) ; renvoie directement les jetons."""
    return svc.register_customer(body.email, body.password)


@router.post("/auth/refresh", response_model=TokenPair, tags=["auth"])
def refresh(body: RefreshRequest, svc: AuthService = Depends(_svc)):
    return svc.refresh(body.refresh_token)


@router.post("/auth/service-token", response_model=TokenPair, tags=["auth"])
def service_token(x_api_key: str | None = Header(default=None), svc: AuthService = Depends(_svc)):
    return svc.service_token(x_api_key)


@router.get("/auth/verify", status_code=204, tags=["auth"])
def verify(request: Request, response: Response, optional: bool = False):
    """Appelé par la gateway NGINX (auth_request) : 204 si le JWT est valide, 401 sinon.

    optional=true (routes publiques comme le catalogue) : l'absence de jeton est acceptée (visiteur
    anonyme), mais un jeton présent doit être valide — un jeton faux ou expiré donne toujours 401.
    """
    header = request.headers.get("Authorization", "")
    if optional and not header:
        response.status_code = 204
        return response
    if not header.lower().startswith("bearer "):
        raise ApiError(401, "UNAUTHENTICATED", "Jeton absent")
    try:
        claims = decode_token(header[7:])
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "UNAUTHENTICATED", "Jeton expiré")
    except jwt.InvalidTokenError:
        raise ApiError(401, "UNAUTHENTICATED", "Jeton invalide")
    response.headers["X-User-Id"] = str(claims["sub"])
    response.headers["X-User-Roles"] = ",".join(claims["roles"])
    response.status_code = 204
    return response


@router.get("/auth/me", response_model=UserOut, tags=["auth"])
def me(principal: Principal = Depends(current_principal), svc: AuthService = Depends(_svc)):
    user = svc.repo.user_by_id(int(principal.user_id))
    if not user:
        raise ApiError(401, "UNAUTHENTICATED", "Utilisateur inconnu")
    return _user_out(user)


@router.post("/admin/users", response_model=UserOut, status_code=201, tags=["admin"])
def create_user(body: UserCreate, admin: Principal = Depends(require_roles("admin")), svc: AuthService = Depends(_svc)):
    return _user_out(svc.create_user(body.email, body.password, list(body.roles), admin.user_id))


@router.post("/admin/roles", response_model=RoleOut, status_code=201, tags=["admin"])
def create_role(body: RoleCreate, admin: Principal = Depends(require_roles("admin")), svc: AuthService = Depends(_svc)):
    role = svc.create_role(body.name, body.description, admin.user_id)
    return RoleOut(id=role.id, name=role.name, description=role.description)


app.include_router(router)

from typing import Literal

from pydantic import BaseModel, Field

RoleName = Literal["admin", "catalog_manager", "analyst", "logistics", "service_account", "customer"]


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int


class UserOut(BaseModel):
    id: int
    email: str
    roles: list[str]
    is_active: bool


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=200)
    roles: list[RoleName] = Field(min_length=1)


class RegisterRequest(BaseModel):
    """Inscription d'un client : aucun choix de rôle possible, le compte reçoit toujours « customer »."""

    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=200)


class RoleCreate(BaseModel):
    name: str = Field(pattern=r"^[a-z_]{3,40}$")
    description: str | None = None


class RoleOut(BaseModel):
    id: int
    name: str
    description: str | None

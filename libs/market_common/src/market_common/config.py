"""Lecture de la configuration depuis le fichier .env à la racine du projet."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv


def _find_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".env.example").exists():
            return parent
    return Path.cwd()


PROJECT_ROOT = _find_root()
load_dotenv(PROJECT_ROOT / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Variable d'environnement manquante : {name} (voir .env.example)")
    return value


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def pg_url(user_env: str, password_env: str, default_user: str | None = None) -> str:
    """URL SQLAlchemy pour le rôle PostgreSQL d'un service."""
    user = os.environ.get(user_env, default_user or "")
    return (
        f"postgresql+psycopg://{user}:{env(password_env)}"
        f"@{env('PG_HOST', 'localhost')}:{env('PG_PORT', '5432')}/{env('PG_DATABASE')}"
    )


SERVICE_URLS = {
    "auth": env("AUTH_URL", "http://127.0.0.1:8005"),
    "orders": env("ORDERS_URL", "http://127.0.0.1:8001"),
    "inventory": env("INVENTORY_URL", "http://127.0.0.1:8002"),
    "payments": env("PAYMENTS_URL", "http://127.0.0.1:8003"),
    "catalog": env("CATALOG_URL", "http://127.0.0.1:8004"),
}

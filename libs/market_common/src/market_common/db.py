"""Connexion PostgreSQL par service (chaque service a son rôle et ne voit que son schéma)."""
from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from .observability import trace_sql


def make_session_factory(url: str) -> sessionmaker[Session]:
    engine = create_engine(url, pool_size=10, max_overflow=5, pool_pre_ping=True, pool_timeout=5)
    trace_sql(engine)  # chaque requête SQL devient une étape de la trace OpenTelemetry
    return sessionmaker(engine, expire_on_commit=False)


def session_dependency(factory: sessionmaker[Session]):
    def _get() -> Iterator[Session]:
        with factory() as session:
            yield session

    return _get

"""Fabrique d'application FastAPI commune : erreurs, observabilité, CORS pour l'UI Angular."""
from __future__ import annotations

from fastapi import FastAPI  # noqa: F401  (type renvoyé)
from fastapi.middleware.cors import CORSMiddleware

from .errors import install_error_handlers
from .observability import TracedFastAPI, instrument, not_traced


def create_app(service: str, title: str, version: str = "1.0.0", description: str = "") -> FastAPI:
    app = TracedFastAPI(title=title, version=version, description=description, telemetry={"exclude": not_traced})
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:4200"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_error_handlers(app)
    instrument(app, service)
    return app

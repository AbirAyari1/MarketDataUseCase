"""Format d'erreur commun à tous les services : {"code", "message", "trace_id"}."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("errors")


class ApiError(Exception):
    """Erreur métier traduite en réponse HTTP."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class NotFound(ApiError):
    def __init__(self, message: str = "Ressource introuvable"):
        super().__init__(404, "NOT_FOUND", message)


class Conflict(ApiError):
    def __init__(self, code: str, message: str):
        super().__init__(409, code, message)


class ServiceUnavailable(ApiError):
    """maybe_processed : la requête a pu être reçue et exécutée par le service appelé (timeout de lecture,
    réponse 5xx). False quand elle n'est certainement pas partie (circuit ouvert, connexion refusée)."""

    def __init__(self, service: str, message: str | None = None, maybe_processed: bool = False):
        super().__init__(503, "DEPENDENCY_UNAVAILABLE", message or f"Le service {service} est indisponible")
        self.maybe_processed = maybe_processed


def _body(request: Request, code: str, message: str) -> dict:
    return {"code": code, "message": message, "trace_id": getattr(request.state, "trace_id", None)}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status_code, content=_body(request, exc.code, exc.message))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        code = {401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "NOT_FOUND"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(request, code, str(exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []))
        return JSONResponse(status_code=400, content=_body(request, "VALIDATION_ERROR", f"{where}: {first.get('msg', 'invalide')}"))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        log.exception("erreur inattendue", extra={"path": request.url.path})
        return JSONResponse(status_code=500, content=_body(request, "INTERNAL_ERROR", "Erreur interne"))

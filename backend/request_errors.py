"""Readable, logged API errors.

Before this module, three kinds of failure never reached the Logs page:

* a request FastAPI rejected as invalid (422) - not logged at all, and the
  browser got a raw JSON list it showed verbatim as a long pop-up;
* an ``HTTPException`` raised on purpose (400/409/500 ...) - not logged;
* an unexpected exception - logged only by uvicorn, without the request.

Every one is now logged under ``mustarrd.requests`` (which the Logs page
bridge forwards) with the method and path, and every response carries a
one-line ``detail`` string the UI can show as-is.
"""
import logging
from typing import Any, Iterable

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("mustarrd.requests")

# Expected, frequent, or not the user's concern: no log line.
_QUIET_STATUSES = {401, 403, 404, 423}


def describe_validation_errors(errors: Iterable[Any]) -> str:
    """``[{"loc": ["body", "release_date"], "msg": "..."}]`` → ``"release_date: ..."``."""
    parts = []
    for error in errors or []:
        if not isinstance(error, dict):
            parts.append(str(error))
            continue
        loc = [str(p) for p in error.get("loc", ()) if p not in ("body", "query", "path")]
        message = str(error.get("msg") or "invalid value")
        parts.append(f"{'.'.join(loc)}: {message}" if loc else message)
    text = "; ".join(parts) or "The request was not valid."
    return text if len(text) <= 500 else text[:497] + "..."


def install(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        detail = describe_validation_errors(exc.errors())
        logger.warning("Request rejected: %s %s - %s", request.method, request.url.path, detail)
        return JSONResponse(status_code=422, content={"detail": f"The request was not valid: {detail}"})

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if exc.status_code >= 500:
            logger.error("%s %s failed (%s): %s", request.method, request.url.path, exc.status_code, exc.detail)
        elif exc.status_code not in _QUIET_STATUSES and request.url.path.startswith("/api"):
            logger.warning("%s %s refused (%s): %s", request.method, request.url.path, exc.status_code, exc.detail)
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}, headers=getattr(exc, "headers", None)
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        logger.exception("Unexpected error in %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": f"Something went wrong ({exc.__class__.__name__}). Details are on the Logs page."},
        )


__all__ = ["install", "describe_validation_errors", "HTTPException"]

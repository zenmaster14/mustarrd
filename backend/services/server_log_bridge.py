import asyncio
import logging
from typing import Optional

from services.log_stream import backend_log_stream

_uvicorn_noise_messages = (
    "Started server process",
    "Waiting for application startup.",
    "Application startup complete.",
    "Shutting down",
    "Waiting for application shutdown.",
    "Application shutdown complete.",
    "Finished server process",
)


_bridged_prefixes = ("uvicorn", "fastapi")


class _ServerLogBridgeHandler(logging.Handler):
    """Forwards log records to the Logs page.

    Two instances exist: one on the uvicorn/fastapi loggers (INFO and up, as
    before), and one on the root logger that forwards Mustarrd's own warnings
    and errors (``api.*``, ``services.*`` ...). Before the second one existed,
    a handled error such as a failed .strm write was only visible in
    ``docker logs``, never on the Logs page.
    """

    def __init__(self, app_only: bool = False):
        super().__init__(level=logging.WARNING if app_only else logging.INFO)
        self._app_only = app_only
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._active = False

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def emit(self, record: logging.LogRecord) -> None:
        if not self._active:
            return
        # One record can reach several bridged loggers as it propagates
        # (uvicorn.error -> uvicorn -> root); forward it once.
        if getattr(record, "_mustarrd_bridged", False):
            return
        if record.name.startswith("uvicorn.access"):
            return
        if record.name.startswith("backend.services.server_log_bridge"):
            return
        if self._app_only and record.name.startswith(_bridged_prefixes):
            # Already forwarded by the uvicorn/fastapi handler; they propagate here too.
            return

        loop = self._loop
        if loop is None or loop.is_closed():
            return

        level = record.levelname.lower()
        if level not in {"debug", "info", "warning", "error"}:
            if level in {"critical", "fatal"}:
                level = "error"
            else:
                level = "info"

        message = record.getMessage()
        if self._app_only:
            message = f"{record.name}: {message}"
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                message = f"{message} ({exc.__class__.__name__}: {exc})"[:4000]
        if record.name.startswith("uvicorn.error"):
            if any(message.startswith(prefix) for prefix in _uvicorn_noise_messages):
                return
        record._mustarrd_bridged = True
        try:
            loop.call_soon_threadsafe(
                asyncio.create_task,
                backend_log_stream.emit(
                    source="server",
                    message=message,
                    level=level,
                ),
            )
        except Exception:
            return

    def start(self) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False


_handler: Optional[_ServerLogBridgeHandler] = None
_app_handler: Optional[_ServerLogBridgeHandler] = None
_target_loggers = ("uvicorn", "uvicorn.error", "fastapi")


def start_server_log_bridge(loop: asyncio.AbstractEventLoop) -> None:
    global _handler, _app_handler
    if _handler is not None:
        return

    handler = _ServerLogBridgeHandler()
    handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    handler.set_loop(loop)

    for logger_name in _target_loggers:
        logger = logging.getLogger(logger_name)
        logger.addHandler(handler)

    handler.start()
    _handler = handler

    app_handler = _ServerLogBridgeHandler(app_only=True)
    app_handler.set_loop(loop)
    logging.getLogger().addHandler(app_handler)
    app_handler.start()
    _app_handler = app_handler


def stop_server_log_bridge() -> None:
    global _handler, _app_handler
    if _app_handler is not None:
        _app_handler.stop()
        logging.getLogger().removeHandler(_app_handler)
        _app_handler = None
    if _handler is None:
        return

    _handler.stop()
    for logger_name in _target_loggers:
        logger = logging.getLogger(logger_name)
        try:
            logger.removeHandler(_handler)
        except Exception:
            continue
    _handler = None

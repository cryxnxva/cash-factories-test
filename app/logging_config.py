import sys
from contextvars import ContextVar
from uuid import uuid4

from loguru import logger

from app.config import get_settings

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_LOG_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
    "{extra[request_id]} | {name}:{function}:{line} - {message}"
)


def new_request_id() -> str:
    return uuid4().hex[:8]


def _inject_request_id(record) -> None:  # noqa: ANN001 - loguru patcher signature
    record["extra"].update(request_id=request_id_var.get())


def configure_logging() -> None:
    """Idempotent loguru setup: stdout sink, level from env, request_id injected
    into every record via contextvar so concurrent requests never interleave ids."""
    logger.remove()
    logger.configure(patcher=_inject_request_id)
    logger.add(sys.stdout, level=get_settings().log_level, format=_LOG_FORMAT)

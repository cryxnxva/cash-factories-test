import re
import time

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.logging_config import logger, new_request_id, request_id_var

# header value gets echoed into logs and responses, so only short opaque ids pass
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attaches an X-Request-ID to every request: reuses a well-formed incoming
    header or mints a short id, exposes it to logs via contextvar, echoes it back
    and writes one completion line with status and duration."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        raw_id = request.headers.get("X-Request-ID", "")
        request_id = raw_id if _VALID_REQUEST_ID.fullmatch(raw_id) else new_request_id()
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.exception(
                "request failed method={} path={} duration_ms={:.1f}",
                request.method,
                request.url.path,
                duration_ms,
            )
            # own 500 instead of re-raising: ServerErrorMiddleware sits outside
            # user middlewares, so a re-raise would produce an error response
            # without the X-Request-ID header
            response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        else:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "request completed method={} path={} status={} duration_ms={:.1f}",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
        finally:
            # without reset the id would leak into unrelated contexts on reuse;
            # must run after logging so the completion line carries the id
            request_id_var.reset(token)

        response.headers["X-Request-ID"] = request_id
        return response

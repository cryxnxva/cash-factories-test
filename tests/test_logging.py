import io

from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger

from app.logging_config import _LOG_FORMAT
from app.main import app
from app.middleware import RequestContextMiddleware


def test_response_contains_generated_request_id():
    client = TestClient(app)
    response = client.get("/")
    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 8
    assert all(c in "0123456789abcdef" for c in request_id)


def test_incoming_request_id_is_reused():
    client = TestClient(app)
    response = client.get("/", headers={"X-Request-ID": "abc12345"})
    assert response.headers["X-Request-ID"] == "abc12345"


def test_completion_log_line_carries_request_id():
    # production format includes {extra[request_id]} - if contextvar injection
    # breaks, the literal placeholder or a wrong id shows up here
    sink = io.StringIO()
    handler_id = logger.add(sink, level="INFO", format=_LOG_FORMAT)
    try:
        client = TestClient(app)
        response = client.get("/", headers={"X-Request-ID": "deadbeef"})
        assert response.status_code == 200
    finally:
        logger.remove(handler_id)

    log_text = sink.getvalue()
    assert "request completed" in log_text
    assert "deadbeef" in log_text
    assert "path=/" in log_text
    assert "status=200" in log_text


def test_error_response_still_carries_request_id():
    local_app = FastAPI()
    local_app.add_middleware(RequestContextMiddleware)

    @local_app.get("/boom")
    def boom() -> None:
        raise RuntimeError("boom")

    client = TestClient(local_app, raise_server_exceptions=False)
    response = client.get("/boom", headers={"X-Request-ID": "err0r123"})
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "err0r123"
    assert response.json() == {"detail": "Internal Server Error"}


def test_malformed_incoming_request_id_is_replaced():
    client = TestClient(app)
    response = client.get("/", headers={"X-Request-ID": "bad id\nINJECTED"})
    request_id = response.headers["X-Request-ID"]
    assert "\n" not in request_id
    assert len(request_id) == 8


def test_sequential_requests_get_unique_ids():
    client = TestClient(app)
    ids = [client.get("/").headers["X-Request-ID"] for _ in range(20)]
    assert len(set(ids)) == 20

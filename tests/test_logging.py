import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger
from sqlalchemy.orm import sessionmaker

import app.main as main_module
from app.database import get_db
from app.logging_config import _LOG_FORMAT
from app.main import app
from app.middleware import RequestContextMiddleware


@pytest.fixture
def client(engine, monkeypatch):
    """App with sqlite-backed session and stubbed scheduler for / requests."""

    class _StubScheduler:
        def get_jobs(self):
            return []

        def start(self):
            pass

        def shutdown(self, wait=False):
            pass

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    monkeypatch.setattr(main_module, "build_scheduler", lambda: _StubScheduler())
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_response_contains_generated_request_id(client):
    response = client.get("/")
    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 8
    assert all(c in "0123456789abcdef" for c in request_id)


def test_incoming_request_id_is_reused(client):
    response = client.get("/", headers={"X-Request-ID": "abc12345"})
    assert response.headers["X-Request-ID"] == "abc12345"


def test_completion_log_line_carries_request_id(client):
    # production format includes {extra[request_id]} - if contextvar injection
    # breaks, the literal placeholder or a wrong id shows up here
    sink = io.StringIO()
    handler_id = logger.add(sink, level="INFO", format=_LOG_FORMAT)
    try:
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


def test_malformed_incoming_request_id_is_replaced(client):
    response = client.get("/", headers={"X-Request-ID": "bad id\nINJECTED"})
    request_id = response.headers["X-Request-ID"]
    assert "\n" not in request_id
    assert len(request_id) == 8


def test_sequential_requests_get_unique_ids(client):
    ids = [client.get("/").headers["X-Request-ID"] for _ in range(20)]
    assert len(set(ids)) == 20



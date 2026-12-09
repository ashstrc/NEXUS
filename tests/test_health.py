import asyncio

import asyncpg
import pytest
from fastapi.testclient import TestClient
from nexus import health
from nexus.config import Settings
from nexus.main import create_app
from redis.exceptions import RedisError


async def up(_: Settings) -> bool:
    return True


def test_liveness_is_independent_of_dependencies(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_probe(_: Settings) -> bool:
        raise AssertionError("Liveness called a dependency")

    monkeypatch.setattr(health, "check_postgres", no_probe)
    monkeypatch.setattr(health, "check_redis", no_probe)
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.get("/healthz")
    assert result.status_code == 200
    assert result.json() == {"status": "alive"}
    assert result.headers["Cache-Control"] == "no-store"


def test_success_readiness(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "check_postgres", up)
    monkeypatch.setattr(health, "check_redis", up)
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.get("/readyz")
    assert result.status_code == 200
    assert result.json() == {
        "status": "ready",
        "dependencies": {"postgres": "up", "redis": "up"},
    }


@pytest.mark.parametrize("dependency", ["postgres", "redis"])
def test_dependency_failure_and_secret_omission(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, dependency: str
) -> None:
    secret = settings.redis_password.get_secret_value()

    async def down(_: Settings) -> bool:
        error_type = asyncpg.PostgresError if dependency == "postgres" else RedisError
        raise error_type(f"connection failed: {secret}")

    monkeypatch.setattr(
        health, "check_postgres", down if dependency == "postgres" else up
    )
    monkeypatch.setattr(health, "check_redis", down if dependency == "redis" else up)
    expected = {"postgres": "up", "redis": "up"}
    expected[dependency] = "down"
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.get("/readyz")
    assert result.status_code == 503
    assert result.json() == {"status": "unavailable", "dependencies": expected}
    assert result.headers["Cache-Control"] == "no-store"
    assert secret not in result.text


@pytest.mark.asyncio
async def test_checks_run_concurrently_and_cancel_on_deadline(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    postgres_started = asyncio.Event()
    redis_started = asyncio.Event()
    postgres_cancelled = asyncio.Event()

    async def postgres(_: Settings) -> bool:
        postgres_started.set()
        try:
            await redis_started.wait()
            await asyncio.Event().wait()
        finally:
            postgres_cancelled.set()
        return True

    async def redis(_: Settings) -> bool:
        redis_started.set()
        await postgres_started.wait()
        return True

    monkeypatch.setattr(health, "check_postgres", postgres)
    monkeypatch.setattr(health, "check_redis", redis)
    async with asyncio.timeout(1):
        result = await health.readiness(settings)
    assert postgres_cancelled.is_set()
    assert result.model_dump() == {
        "status": "unavailable",
        "dependencies": {"postgres": "down", "redis": "up"},
    }


def test_false_probe_result_is_down(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unexpected_reply(_: Settings) -> bool:
        return False

    monkeypatch.setattr(health, "check_postgres", up)
    monkeypatch.setattr(health, "check_redis", unexpected_reply)
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.get("/readyz")
    assert result.status_code == 503
    assert result.json()["dependencies"]["redis"] == "down"


def test_metadata_and_surface(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        version = client.get("/version")
        assert version.status_code == 200
        assert version.json() == {
            "service": "nexus-control-plane",
            "version": "0.1.0",
            "milestone": "M0",
        }
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404
        assert client.post("/tasks").status_code == 404
        assert (
            client.get("/healthz", headers={"Host": "external.example"}).status_code
            == 400
        )
        assert {
            route.path
            for route in create_app(settings).routes
            if hasattr(route, "path")
        } == {
            "/healthz",
            "/readyz",
            "/version",
        }

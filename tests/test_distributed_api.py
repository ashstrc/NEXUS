import pytest
from fastapi.testclient import TestClient
from nexus.config import Settings
from nexus.main import create_app


@pytest.mark.parametrize(
    "headers,body,status,code",
    [
        ({"Origin": "http://127.0.0.1:3001"}, b"{}", 403, "origin_denied"),
        ({"Content-Type": "text/plain"}, b"{}", 415, "json_required"),
        ({}, b'{"version_id":"a","version_id":"b"}', 422, "duplicate_json_key"),
        (
            {},
            b'{"version_id":"00000000-0000-0000-0000-000000000000","secret":true}',
            422,
            "invalid_run_request",
        ),
        ({"Idempotency-Key": ""}, b"{}", 400, "invalid_idempotency_key"),
    ],
)
def test_distributed_submission_uses_strict_boundary(
    settings: Settings,
    headers: dict[str, str],
    body: bytes,
    status: int,
    code: str,
) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8766") as client:
        response = client.post(
            "/v1/distributed-runs",
            content=body,
            headers={
                "Content-Type": "application/json",
                "Idempotency-Key": "synthetic",
                **headers,
            },
        )
    assert response.status_code == status and response.json() == {"error": code}
    assert response.headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize(
    "policy",
    [
        None,
        {"max_attempts": True},
        {"max_attempts": "3"},
        {"max_attempts": 0},
        {"max_attempts": 6},
        {"attempt_timeout_seconds": 0},
        {"attempt_timeout_seconds": 121},
        {"retry_synthetic_failure": 1},
        {"unexpected": True},
    ],
)
def test_strict_policy(settings: Settings, policy: object) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8766") as client:
        response = client.post(
            "/v1/distributed-runs",
            headers={"Idempotency-Key": "synthetic"},
            json={
                "version_id": "00000000-0000-0000-0000-000000000000",
                "policy": policy,
            },
        )
    assert response.status_code == 422 and response.json() == {
        "error": "invalid_run_request"
    }


@pytest.mark.parametrize("body", [[], None, {"reason": "private"}])
def test_cancel_requires_empty_json_object(settings: Settings, body: object) -> None:
    import json

    with TestClient(create_app(settings), base_url="http://127.0.0.1:8766") as client:
        response = client.post(
            "/v1/distributed-runs/00000000-0000-0000-0000-000000000000/cancel",
            content=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 422 and response.json() == {
        "error": "invalid_cancellation_request"
    }

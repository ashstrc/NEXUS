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

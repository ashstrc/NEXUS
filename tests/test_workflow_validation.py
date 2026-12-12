import pytest
from fastapi.testclient import TestClient
from nexus.config import Settings
from nexus.main import create_app

from tests.test_workflow import task, workflow


def test_validation_uses_canonical_engine_without_database(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:3001") as client:
        headers = {"Origin": "http://127.0.0.1:3001", "Sec-Fetch-Site": "same-origin"}
        tasks = [task("tail", "root"), task("root")]
        first = client.post(
            "/v1/workflow-validation", json=workflow(*tasks), headers=headers
        )
        second = client.post(
            "/v1/workflow-validation", json=workflow(*reversed(tasks)), headers=headers
        )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["task_order"] == ["root", "tail"]
    assert len(first.json()["definition_hash"]) == 64
    assert first.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "body,origin,expected,code",
    [
        ('{"secret":true,"secret":false}', None, 422, "duplicate_json_key"),
        ('{"unknown":"private"}', None, 422, "invalid_definition"),
        ("{}", "http://localhost:9999", 403, "origin_denied"),
    ],
)
def test_validation_preserves_strict_transport_and_redaction(
    settings: Settings, body: str, origin: str | None, expected: int, code: str
) -> None:
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    with TestClient(create_app(settings), base_url="http://localhost:8766") as client:
        response = client.post("/v1/workflow-validation", content=body, headers=headers)
    assert response.status_code == expected
    assert response.json() == {"error": code}

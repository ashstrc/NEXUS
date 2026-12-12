import pytest
from fastapi.testclient import TestClient
from nexus.config import Settings
from nexus.main import create_app
from nexus.workflow import MAX_BODY

from tests.test_workflow import task, workflow


@pytest.mark.parametrize(
    "headers,body,status,error",
    [
        ({"Content-Type": "text/plain"}, b"{}", 415, "json_required"),
        (
            {"Content-Type": "application/json; charset=latin1"},
            b"{}",
            415,
            "json_required",
        ),
        ({"Content-Encoding": "gzip"}, b"{}", 415, "unsupported_encoding"),
        ({"Origin": "https://untrusted.example"}, b"{}", 403, "origin_denied"),
        ({"Origin": "http://127.0.0.1:3001"}, b"{}", 403, "origin_denied"),
        ({"Origin": "null"}, b"{}", 403, "origin_denied"),
        ({"Sec-Fetch-Site": "cross-site"}, b"{}", 403, "origin_denied"),
        ({"Sec-Fetch-Site": "same-site"}, b"{}", 403, "origin_denied"),
        (
            {"Origin": "http://127.0.0.1:8766", "Sec-Fetch-Site": "same-origin"},
            b"{}",
            422,
            "invalid_definition",
        ),
        ({}, b'{"schema_version":1, "schema_version":2}', 422, "duplicate_json_key"),
        ({}, b"arbitrary-secret", 400, "invalid_json"),
        ({}, b" " * (MAX_BODY + 1), 413, "body_too_large"),
        ({}, b'{"secret":"arbitrary-secret"}', 422, "invalid_definition"),
    ],
)
def test_safe_mutation_errors(
    settings: Settings, headers: dict[str, str], body: bytes, status: int, error: str
) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8766") as client:
        response = client.post(
            "/v1/workflows",
            headers={
                "content-type": "application/json",
                **{k.lower(): v for k, v in headers.items()},
            },
            content=body,
        )
    assert response.status_code == status
    assert response.json() == {"error": error}
    assert response.headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in response.headers


def test_chunked_oversize_origin_and_host(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="http://localhost:8766") as client:
        result = client.post(
            "/v1/workflows",
            content=iter([b" " * MAX_BODY, b"0"]),
            headers={
                "Content-Type": "application/json",
                "Origin": "http://localhost:8766",
            },
        )
        assert result.status_code == 413
        assert (
            client.post(
                "/v1/workflows",
                headers={"Host": "foreign.example"},
                json=workflow(task("a")),
            ).status_code
            == 400
        )
        result = client.options(
            "/v1/runs",
            headers={
                "Origin": "http://foreign.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert result.status_code == 405
        assert "access-control-allow-origin" not in result.headers


def test_duplicate_headers_rejected(settings: Settings) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        for name, value in (
            ("content-type", "application/json"),
            ("origin", "http://127.0.0.1"),
            ("idempotency-key", "test"),
        ):
            headers = [(name, value), (name, value)]
            if name != "content-type":
                headers.append(("content-type", "application/json"))
            result = client.post("/v1/runs", headers=headers, content=b"{}")
            assert result.status_code == 400
            assert result.json() == {"error": "invalid_headers"}


@pytest.mark.parametrize("key", [None, "", "a" * 65, "a b", "a/b"])
def test_invalid_idempotency_keys(settings: Settings, key: str | None) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.post(
            "/v1/runs", headers={} if key is None else {"Idempotency-Key": key}, json={}
        )
    assert result.status_code == 400
    assert result.json() == {"error": "invalid_idempotency_key"}


@pytest.mark.parametrize(
    "path,error,status",
    [
        ("/v1/workflows?limit=51", "invalid_parameter", 422),
        ("/v1/runs?limit=0", "invalid_parameter", 422),
        ("/v1/runs?cursor=secret", "invalid_uuid", 400),
        ("/v1/workflows/secret", "invalid_uuid", 400),
        ("/v1/runs/secret", "invalid_uuid", 400),
        ("/v1/workflows/secret/versions/2147483648", "invalid_parameter", 422),
    ],
)
def test_read_parameters_are_bounded_and_redacted(
    settings: Settings, path: str, error: str, status: int
) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        result = client.get(path)
    assert result.status_code == status
    assert result.json() == {"error": error}

"""Submit a synthetic retry, observe its durable schedule, and cancel the run."""

import argparse
import time
from typing import Any
from uuid import uuid4

from scripts.distributed_examples import ROUTE
from scripts.reference_examples import http


def demonstrate(api: str, web: str | None) -> list[dict[str, Any]]:
    # The opt-in policy permits deterministic retries of the existing fail handler.
    version = http(
        api,
        "/v1/workflows",
        {
            "name": f"retry-example-{uuid4().hex}",
            "schema_version": 1,
            "tasks": [
                {"id": "fail", "depends_on": [], "handler": {"type": "fail"}},
                {
                    "id": "dependent",
                    "depends_on": ["fail"],
                    "handler": {"type": "constant", "value": 1},
                },
            ],
        },
        status=201,
    )
    key = f"example-{uuid4().hex}"
    body = {
        "version_id": version["id"],
        "policy": {"max_attempts": 5, "retry_synthetic_failure": True},
    }
    run = http(api, ROUTE, body, key, status=202)
    path = f"{ROUTE}/{run['id']}"
    deadline = time.monotonic() + 15
    while True:
        observed = http(api, path)
        failure, dependent = observed["tasks"]
        if failure["status"] == "retry_wait":
            assert dependent["status"] == "pending"
            assert failure["attempts"][-1]["retry_at"] == failure["next_eligible_at"]
            print(
                f"{run['id']} attempt {failure['attempt_count']} failed; next eligible {failure['next_eligible_at']}"
            )
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Retry example did not reach a scheduled retry")
        time.sleep(0.05)
    cancelled = http(api, f"{path}/cancel", {})
    assert cancelled["status"] == "cancelled"
    assert http(api, f"{path}/cancel", {}) == cancelled
    assert http(api, ROUTE, body, key) == cancelled
    final = http(api, path)
    assert [task["status"] for task in final["tasks"]] == ["cancelled", "cancelled"]
    assert all(task["next_eligible_at"] is None for task in final["tasks"])
    if web:
        assert http(web + "/api", path) == final
    print(f"{run['id']} cancelled with committed attempt history.")
    return [final]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8766")
    parser.add_argument(
        "--web", help="Dashboard origin whose same-origin proxy should be checked"
    )
    args = parser.parse_args()
    demonstrate(args.api, args.web)


if __name__ == "__main__":
    main()

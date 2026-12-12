"""Submit the synthetic diamonds asynchronously and check persisted task owners."""

import argparse
import json
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from scripts.reference_examples import ORDER, example_versions, http

ROUTE = "/v1/distributed-runs"


def await_run(base: str, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        run = http(base, f"{ROUTE}/{run_id}")
        if run["status"] in {"succeeded", "failed"}:
            return run
        time.sleep(0.25)
    raise RuntimeError("Distributed example did not reach a terminal state")


def submit(base: str) -> list[dict[str, Any]]:
    runs = []
    for version, expected in zip(
        example_versions(base), ("succeeded", "failed"), strict=True
    ):
        body = {"version_id": version["id"]}
        key = f"example-{uuid4().hex}"
        queued = http(base, ROUTE, body, key, status=202)
        assert queued["status"] == "queued"
        assert http(base, ROUTE, body, key)["id"] == queued["id"]
        run = await_run(base, queued["id"])
        assert run["status"] == expected
        assert [task["task_id"] for task in run["tasks"]] == ORDER
        assert [task["depends_on"] for task in run["tasks"]] == [
            [],
            ["source"],
            ["source"],
            ["left", "right"],
        ]
        assert run["tasks"][2]["output"] == 7
        if expected == "succeeded":
            assert run["tasks"][3]["output"] == {"left": 3, "right": 7}
        else:
            assert [task["error_code"] for task in run["tasks"]] == [
                None,
                "synthetic_failure",
                None,
                "dependency_failed",
            ]
        print(
            f"{version['definition']['name']} v{version['version']} {run['id']} {run['status']}"
        )
        for task in run["tasks"]:
            owner = task["worker_id"]
            assert "claim_token" not in task
            if task["status"] == "skipped":
                assert owner is None
            else:
                assert str(UUID(owner)) == owner
            print(f"  {task['task_id']:<8} {task['status']:<9} {owner or ''}")
        runs.append(run)
    return runs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8766")
    parser.add_argument(
        "--web", help="Dashboard origin whose same-origin proxy should be checked"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--save", type=Path, help="Save terminal responses for restart verification"
    )
    group.add_argument(
        "--verify", type=Path, help="Verify saved responses without submitting"
    )
    args = parser.parse_args()
    runs = json.loads(args.verify.read_text()) if args.verify else submit(args.api)
    for run in runs:
        path = f"{ROUTE}/{run['id']}"
        assert http(args.api, path) == run
        if args.web:
            assert http(args.web + "/api", path) == run
    if args.save:
        args.save.write_text(json.dumps(runs), encoding="utf-8")
    print(f"Verified {len(runs)} persisted distributed runs.")


if __name__ == "__main__":
    main()

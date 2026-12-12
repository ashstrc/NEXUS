"""Submit the synthetic diamond examples or verify saved runs after a restart."""

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
OPENER = build_opener(ProxyHandler({}))
ORDER = ["source", "left", "right", "join"]


def http(
    base: str,
    path: str,
    body: dict[str, Any] | None = None,
    key: str | None = None,
    *,
    status: int = 200,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if key is not None:
        headers["Idempotency-Key"] = key
    req = Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with OPENER.open(req, timeout=8) as response:
        assert response.status == status
        result: dict[str, Any] = json.load(response)
        return result


def verify_runs(base: str, runs: list[dict[str, Any]]) -> None:
    for saved in runs:
        persisted = http(base, f"/v1/runs/{saved['id']}")
        assert persisted == saved


def example_versions(base: str) -> list[dict[str, Any]]:
    name = f"synthetic-diamond-{uuid4().hex}"
    versions: list[dict[str, Any]] = []
    for filename in ("diamond.json", "failure.json"):
        doc = json.loads((ROOT / "examples" / filename).read_text(encoding="utf-8"))
        doc["name"] = name
        path = (
            "/v1/workflows"
            if not versions
            else f"/v1/workflows/{versions[0]['workflow_id']}/versions"
        )
        version = http(base, path, doc, status=201)
        assert (
            version["version"] == len(versions) + 1 and version["task_order"] == ORDER
        )
        versions.append(version)
    return versions


def submit(base: str) -> list[dict[str, Any]]:
    versions = example_versions(base)
    runs = []
    for version, expected in zip(versions, ("succeeded", "failed"), strict=True):
        key = f"example-{uuid4().hex}"
        body = {"version_id": version["id"]}
        run = http(base, "/v1/runs", body, key, status=201)
        assert http(base, "/v1/runs", body, key) == run
        assert run["status"] == expected
        assert [task["task_id"] for task in run["tasks"]] == ORDER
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
        "--save", type=Path, help="Save synthetic run responses to verify after restart"
    )
    group.add_argument(
        "--verify", type=Path, help="Read and verify saved responses without submitting"
    )
    args = parser.parse_args()
    runs = json.loads(args.verify.read_text()) if args.verify else submit(args.api)
    verify_runs(args.api, runs)
    if args.web:
        verify_runs(args.web + "/api", runs)
    if args.save:
        args.save.write_text(json.dumps(runs), encoding="utf-8")
    print(f"Verified {len(runs)} persisted synthetic runs.")


if __name__ == "__main__":
    main()

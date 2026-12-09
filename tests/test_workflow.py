import json
from pathlib import Path
from typing import Any

import pytest
from nexus.workflow import (
    MAX_BODY,
    ContractError,
    Definition,
    Graph,
    TaskResult,
    build_graph,
    definition_hash,
    execute,
    parse_json,
)
from pydantic import ValidationError


def task(task_id: str, *deps: str, **handler: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "depends_on": list(deps),
        "handler": handler or {"type": "constant", "value": None},
    }


def workflow(*tasks: dict[str, Any], name: str = "fixture") -> dict[str, Any]:
    return {"schema_version": 1, "name": name, "tasks": list(tasks)}


def graph(*tasks: dict[str, Any]) -> Graph:
    return build_graph(Definition.model_validate(workflow(*tasks)))


def test_diamond_forward_references_and_disconnected_nodes() -> None:
    tasks = [
        task("join", "right", "left", type="collect", task_ids=["right", "left"]),
        task("right", "base", type="add", values=[10, 5]),
        task("separate"),
        task("base"),
        task("left", "base", type="constant", value={"b": 1, "a": 2}),
    ]
    first = graph(*tasks)
    tasks[0]["depends_on"].reverse()
    tasks[0]["handler"]["task_ids"].reverse()
    second = graph(*reversed(tasks))
    assert first.order == second.order == ["base", "left", "right", "join", "separate"]
    assert first.serialized == second.serialized
    assert definition_hash(first.serialized) == definition_hash(second.serialized)
    assert execute(first) == execute(second)
    join = execute(first).tasks[3]
    assert join == TaskResult(
        "join", 3, ["left", "right"], "succeeded", '{"left":{"a":2,"b":1},"right":15}'
    )


@pytest.mark.parametrize(
    "code,tasks",
    [
        ("duplicate_task", [task("a"), task("a")]),
        ("unknown_dependency", [task("a", "b")]),
        ("duplicate_dependency", [task("a"), task("b", "a", "a")]),
        ("self_dependency", [task("a", "a")]),
        ("cycle", [task("a", "b"), task("b", "c"), task("c", "a"), task("root")]),
        ("invalid_collection", [task("a"), task("b", type="collect", task_ids=["a"])]),
        (
            "invalid_collection",
            [task("a"), task("b", "a", type="collect", task_ids=["a", "a"])],
        ),
    ],
)
def test_invalid_graph(code: str, tasks: list[dict[str, Any]]) -> None:
    with pytest.raises(ContractError, match=f"^{code}$"):
        graph(*tasks)


def test_maximum_chain_and_late_cycle_are_iterative() -> None:
    tasks = [task("node0"), *(task(f"node{i}", f"node{i - 1}") for i in range(1, 64))]
    assert graph(*reversed(tasks)).order == [f"node{i}" for i in range(64)]
    tasks[0]["depends_on"] = ["node63"]
    with pytest.raises(ContractError, match="cycle"):
        graph(*tasks)


def test_total_edge_cap() -> None:
    roots = [task(f"root{i}") for i in range(16)]
    ids = [entry["id"] for entry in roots]
    leaves = [task(f"leaf{i}", *ids) for i in range(16)]
    assert len(graph(*roots, *leaves).order) == 32
    with pytest.raises(ContractError, match="too_many_edges"):
        graph(*roots, *leaves, task("extra", "root0"))


@pytest.mark.parametrize(
    "definition",
    [
        workflow(),
        workflow(*(task(f"node{i}") for i in range(65))),
        workflow(task("a", *(f"node{i}" for i in range(17)))),
        workflow(task("A")),
        workflow(task("a\n")),
        workflow(task("a" * 65)),
        workflow(task("a"), name=""),
        workflow({"id": "a", "handler": {"type": "fail"}}),
        workflow({**task("a"), "unknown": "field"}),
        workflow(task("a", type="shell")),
        workflow(task("a", type="fail", message="extra")),
        workflow(task("a", type="constant")),
        workflow(task("a", type="add", values=[])),
        workflow(task("a", type="add", values=[0] * 17)),
        workflow(task("a", type="add", values=[1_000_001])),
        workflow(task("a", type="add", values=[True])),
        workflow(task("a", type="add", values=["1"])),
        workflow(task("a", type="add", values=[1.0])),
        workflow(task("a", type="collect", task_ids=[])),
        {**workflow(task("a")), "schema_version": True},
        {**workflow(task("a")), "schema_version": 2},
        {**workflow(task("a")), "extra": None},
    ],
)
def test_schema_is_strict(definition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Definition.model_validate(definition)


@pytest.mark.parametrize(
    "body,code,status",
    [
        (b'{"a":{"value":1,"val\\u0075e":2}}', "duplicate_json_key", 422),
        (b"NaN", "invalid_json_number", 422),
        (b"-Infinity", "invalid_json_number", 422),
        (b"1e999", "invalid_json_number", 422),
        (b"9007199254740992", "invalid_json_number", 422),
        (b"9" * 5000, "invalid_json_number", 422),
        (b'"\xff"', "invalid_json", 400),
        (b'"\\ud800"', "invalid_json_string", 422),
        (b'"\\u0000"', "invalid_json_string", 422),
        (b"1 2", "invalid_json", 400),
        (b'{"bad": 1,}', "invalid_json", 400),
        (b"[" * 24 + b"0" + b"]" * 24, "json_limit", 422),
        (b"[" * 3000 + b"0" + b"]" * 3000, "json_limit", 422),
        (b'"' + b"x" * 2049 + b'"', "json_limit", 422),
        (b"[" + b"0," * 128 + b"0]", "json_limit", 422),
        (b" " * MAX_BODY + b"0", "body_too_large", 413),
    ],
)
def test_strict_json(body: bytes, code: str, status: int) -> None:
    with pytest.raises(ContractError, match=f"^{code}$") as error:
        parse_json(body)
    assert error.value.status == status


def test_json_boundary_and_unicode() -> None:
    assert parse_json(b" " * (MAX_BODY - 1) + b"0") == 0
    assert parse_json(b"[" * 23 + b"0" + b"]" * 23) is not None
    assert parse_json(json.dumps("😀").encode()) == "😀"
    assert parse_json(json.dumps("é" * 2048).encode()) == "é" * 2048


def test_many_json_values_are_bounded() -> None:
    with pytest.raises(ContractError, match="json_limit"):
        parse_json(json.dumps([[0] * 128] * 64).encode())


def test_failure_propagates_transitively_and_independent_tasks_complete() -> None:
    execution = execute(
        graph(
            task("z-independent", type="add", values=[-1_000_000, 1_000_000]),
            task("b-skip", "a-fail", type="fail"),
            task("a-fail", type="fail"),
            task("c-skip", "b-skip"),
            task("n-null"),
        )
    )
    assert execution.status == "failed"
    assert [(t.task_id, t.status, t.output, t.error) for t in execution.tasks] == [
        ("a-fail", "failed", None, "synthetic_failure"),
        ("b-skip", "skipped", None, "dependency_failed"),
        ("c-skip", "skipped", None, "dependency_failed"),
        ("n-null", "succeeded", "null", None),
        ("z-independent", "succeeded", "0", None),
    ]


def test_collect_fan_in_and_utf8_result_limits() -> None:
    large = "😀" * 1500
    execution = execute(
        graph(
            task("a", type="constant", value=large),
            task("b", type="constant", value=large),
            task("c", "a", "b", type="collect", task_ids=["a", "b"]),
            task("d", "c"),
            task("z", type="constant", value=[large, large]),
        )
    )
    assert execution.status == "failed"
    assert [t.error for t in execution.tasks] == [
        None,
        None,
        "result_limit",
        "dependency_failed",
        "result_limit",
    ]


def test_published_schema_matches_the_application() -> None:
    doc = json.loads(Path("docs/workflow-schema-v1.json").read_bytes())
    assert doc.pop("$schema") == "https://json-schema.org/draft/2020-12/schema"
    assert doc == Definition.model_json_schema()

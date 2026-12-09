"""Workflow schema, canonicalization and the pure reference executor."""

import hashlib
import heapq
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

MAX_BODY = 65536
MAX_DEPTH = 24
MAX_STRING = 2048
MAX_ITEMS = 128
MAX_VALUES = 8192
MAX_NUMBER = 2**53 - 1
MAX_TASKS = 64
MAX_DEPS = 16
MAX_EDGES = 256
MAX_RESULT = 8192

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")
]
Operand = Annotated[int, Field(ge=-1_000_000, le=1_000_000)]


class ContractError(Exception):
    def __init__(self, code: str, status: int = 422) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


class StrictModel(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )


class Constant(StrictModel):
    type: Literal["constant"]
    value: JsonValue


class Add(StrictModel):
    type: Literal["add"]
    values: Annotated[list[Operand], Field(min_length=1, max_length=16)]


class Collect(StrictModel):
    type: Literal["collect"]
    task_ids: Annotated[list[Identifier], Field(min_length=1, max_length=MAX_DEPS)]


class Fail(StrictModel):
    type: Literal["fail"]


class Task(StrictModel):
    id: Identifier
    depends_on: Annotated[list[Identifier], Field(max_length=MAX_DEPS)]
    handler: Annotated[Constant | Add | Collect | Fail, Field(discriminator="type")]


class Definition(StrictModel):
    schema_version: Annotated[int, Field(ge=1, le=1)]
    name: Identifier
    tasks: Annotated[list[Task], Field(min_length=1, max_length=MAX_TASKS)]


def canonical(value: JsonValue) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("duplicate_json_key")
        result[key] = value
    return result


def invalid_number(_: str) -> JsonValue:
    raise ContractError("invalid_json_number")


def parse_integer(value: str) -> int:
    if len(value.lstrip("-")) > 16:
        raise ContractError("invalid_json_number")
    return int(value)


def check_string(value: str) -> None:
    if len(value) > MAX_STRING:
        raise ContractError("json_limit")
    if "\x00" in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError("invalid_json_string")


def check_json(value: JsonValue) -> None:
    """Limit nesting and container sizes without recursion."""
    stack = [(value, 1)]
    count = 0
    while stack:
        item, depth = stack.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_VALUES:
            raise ContractError("json_limit")
        if isinstance(item, dict | list):
            if len(item) > MAX_ITEMS:
                raise ContractError("json_limit")
            children: Iterable[JsonValue]
            if isinstance(item, dict):
                for key in item:
                    check_string(key)
                children = item.values()
            else:
                children = item
            stack.extend((child, depth + 1) for child in children)
        elif isinstance(item, str):
            check_string(item)
        elif isinstance(item, int | float):
            if abs(item) > MAX_NUMBER or (
                isinstance(item, float) and not math.isfinite(item)
            ):
                raise ContractError("invalid_json_number")


def parse_json(body: bytes) -> JsonValue:
    if len(body) > MAX_BODY:
        raise ContractError("body_too_large", 413)
    try:
        value: JsonValue = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=invalid_number,
            parse_int=parse_integer,
        )
    except RecursionError:
        raise ContractError("json_limit") from None
    except (ValueError, UnicodeError):
        raise ContractError("invalid_json", 400) from None
    check_json(value)
    return value


@dataclass(frozen=True)
class Graph:
    definition: Definition
    ordered_tasks: tuple[Task, ...]

    @property
    def serialized(self) -> str:
        value = self.definition.model_dump(mode="json")
        value["tasks"].sort(key=lambda task: task["id"])
        for task in value["tasks"]:
            task["depends_on"].sort()
            if task["handler"]["type"] == "collect":
                task["handler"]["task_ids"].sort()
        return canonical(value)

    @property
    def order(self) -> list[str]:
        return [task.id for task in self.ordered_tasks]


def build_graph(definition: Definition) -> Graph:
    tasks = {task.id: task for task in definition.tasks}
    if len(tasks) != len(definition.tasks):
        raise ContractError("duplicate_task")
    if sum(len(task.depends_on) for task in tasks.values()) > MAX_EDGES:
        raise ContractError("too_many_edges")
    successors: dict[str, list[str]] = {task_id: [] for task_id in tasks}
    indegree = {}
    for task in tasks.values():
        dependencies = set(task.depends_on)
        if len(dependencies) != len(task.depends_on):
            raise ContractError("duplicate_dependency")
        if task.id in dependencies:
            raise ContractError("self_dependency")
        if dependencies - tasks.keys():
            raise ContractError("unknown_dependency")
        if isinstance(task.handler, Collect):
            requested = set(task.handler.task_ids)
            if requested - dependencies or len(requested) != len(task.handler.task_ids):
                raise ContractError("invalid_collection")
        indegree[task.id] = len(dependencies)
        for dependency in dependencies:
            successors[dependency].append(task.id)

    ready = [task_id for task_id, count in indegree.items() if count == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        task_id = heapq.heappop(ready)
        ordered.append(tasks[task_id])
        for successor in successors[task_id]:
            indegree[successor] -= 1
            if indegree[successor] == 0:
                heapq.heappush(ready, successor)
    if len(ordered) != len(tasks):
        raise ContractError("cycle")
    return Graph(definition, tuple(ordered))


def definition_hash(serialized: str) -> str:
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def parse_uuid(value: str) -> UUID:
    try:
        parsed = UUID(value)
    except ValueError:
        raise ContractError("invalid_uuid", 400) from None
    if str(parsed) != value.lower():
        raise ContractError("invalid_uuid", 400)
    return parsed


TaskStatus = Literal["succeeded", "failed", "skipped"]
RunStatus = Literal["succeeded", "failed"]


@dataclass(frozen=True)
class TaskResult:
    task_id: str
    position: int
    depends_on: list[str]
    status: TaskStatus
    # Encoded JSON distinguishes a successful JSON null from a missing result.
    output: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class Execution:
    status: RunStatus
    tasks: list[TaskResult]


def encode_result(value: JsonValue) -> str:
    try:
        check_json(value)
    except ContractError:
        raise ContractError("result_limit") from None
    result = canonical(value)
    if len(result.encode("utf-8")) > MAX_RESULT:
        raise ContractError("result_limit")
    return result


def run_handler(
    handler: Constant | Add | Collect | Fail, outputs: dict[str, str]
) -> str:
    match handler:
        case Constant(value=value):
            return encode_result(value)
        case Add(values=values):
            return encode_result(sum(values))
        case Collect(task_ids=task_ids):
            # Fan-in is bounded, and every dependency was independently bounded.
            return encode_result(
                {task_id: json.loads(outputs[task_id]) for task_id in task_ids}
            )
        case Fail():
            raise ContractError("synthetic_failure")


def execute(graph: Graph) -> Execution:
    results = []
    outputs: dict[str, str] = {}
    failed = False
    for position, task in enumerate(graph.ordered_tasks):
        dependencies = sorted(task.depends_on)
        if any(dependency not in outputs for dependency in dependencies):
            result = TaskResult(
                task.id, position, dependencies, "skipped", error="dependency_failed"
            )
        else:
            try:
                output = run_handler(task.handler, outputs)
            except ContractError as error:
                failed = True
                result = TaskResult(
                    task.id, position, dependencies, "failed", error=error.code
                )
            else:
                outputs[task.id] = output
                result = TaskResult(
                    task.id, position, dependencies, "succeeded", output=output
                )
        results.append(result)
    return Execution("failed" if failed else "succeeded", results)

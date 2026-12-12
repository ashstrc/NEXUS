"""Versioned HTTP interface for local workflow definitions and reference runs."""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from pydantic import Field, JsonValue, ValidationError

from nexus.workflow import (
    MAX_BODY,
    ContractError,
    Definition,
    Graph,
    StrictModel,
    build_graph,
    definition_hash,
    parse_json,
    parse_uuid,
)
from nexus.workflow_store import Item, WorkflowStore

JSON_MEDIA_TYPE = re.compile(
    r"application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|\"utf-8\"))?", re.I
)
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", re.I)
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_.-]{1,64}")
Limit = Annotated[int, Query(ge=1, le=50)]
UUIDCursor = Annotated[str | None, Query(max_length=36)]
VersionCursor = Annotated[int | None, Query(ge=1, le=2**31 - 1)]
VersionNumber = Annotated[int, Path(ge=1, le=2**31 - 1)]


class RunRequest(StrictModel):
    version_id: Annotated[str, Field(min_length=36, max_length=36)]


def single_header(request: Request, name: str) -> str | None:
    values = request.headers.getlist(name)
    if len(values) > 1:
        raise ContractError("invalid_headers", 400)
    return values[0] if values else None


async def request_json(request: Request) -> JsonValue:
    host = single_header(request, "host")
    origin = single_header(request, "origin")
    site = single_header(request, "sec-fetch-site")
    if (
        host is None
        or not LOCAL_HOST.fullmatch(host)
        or (
            origin is not None
            and origin != f"{request.scope['scheme']}://{host.lower()}"
        )
        or site not in {None, "none", "same-origin"}
    ):
        raise ContractError("origin_denied", 403)
    content_type = single_header(request, "content-type")
    if not content_type or not JSON_MEDIA_TYPE.fullmatch(content_type.strip()):
        raise ContractError("json_required", 415)
    encoding = single_header(request, "content-encoding")
    if encoding is not None and encoding.lower() != "identity":
        raise ContractError("unsupported_encoding", 415)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise ContractError("body_too_large", 413)
        body.extend(chunk)
    return parse_json(bytes(body))


async def request_graph(request: Request) -> Graph:
    value = await request_json(request)
    try:
        return build_graph(Definition.model_validate(value))
    except ValidationError:
        raise ContractError("invalid_definition") from None


def idempotency_key(request: Request) -> str:
    key = single_header(request, "idempotency-key")
    if not key or not IDEMPOTENCY_KEY.fullmatch(key):
        raise ContractError("invalid_idempotency_key", 400)
    return key


async def run_request(request: Request) -> tuple[UUID, str]:
    value = await request_json(request)
    key = idempotency_key(request)
    try:
        body = RunRequest.model_validate(value)
    except ValidationError:
        raise ContractError("invalid_run_request") from None
    return parse_uuid(body.version_id), key


def create_router(store: WorkflowStore) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post("/workflow-validation")
    async def validate_workflow(request: Request) -> Item:
        graph = await request_graph(request)
        return {
            "definition_hash": definition_hash(graph.serialized),
            "task_order": [task_id for task_id in graph.order],
        }

    @router.post("/workflows", status_code=201)
    async def create_workflow(request: Request, response: Response) -> Item:
        result = await store.create_workflow(await request_graph(request))
        response.headers["Location"] = (
            f"/v1/workflows/{result['workflow_id']}/versions/1"
        )
        return result

    @router.get("/workflows")
    async def list_workflows(
        limit: Limit = 20,
        cursor: UUIDCursor = None,
        name: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_-]{0,63}$")] = None,
    ) -> Item:
        if name is not None:
            if cursor is not None:
                raise ContractError("invalid_parameter")
            return await store.lookup_workflow(name)
        return await store.list_workflows(
            limit, parse_uuid(cursor) if cursor is not None else None
        )

    @router.get("/workflows/{workflow_id}")
    async def get_workflow(workflow_id: str) -> Item:
        return await store.get_workflow(parse_uuid(workflow_id))

    @router.post("/workflows/{workflow_id}/versions", status_code=201)
    async def create_version(
        workflow_id: str, request: Request, response: Response
    ) -> Item:
        result = await store.create_version(
            parse_uuid(workflow_id), await request_graph(request)
        )
        response.headers["Location"] = (
            f"/v1/workflows/{result['workflow_id']}/versions/{result['version']}"
        )
        return result

    @router.get("/workflows/{workflow_id}/versions")
    async def list_versions(
        workflow_id: str, limit: Limit = 20, cursor: VersionCursor = None
    ) -> Item:
        return await store.list_versions(parse_uuid(workflow_id), limit, cursor)

    @router.get("/workflows/{workflow_id}/versions/{number}")
    async def get_version(workflow_id: str, number: VersionNumber) -> Item:
        return await store.get_version(parse_uuid(workflow_id), number)

    @router.post("/runs", status_code=201)
    async def submit_run(request: Request, response: Response) -> Item:
        version_id, key = await run_request(request)
        result, created = await store.submit(version_id, key)
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/v1/runs/{result['id']}"
        return result

    @router.get("/runs")
    async def list_runs(limit: Limit = 20, cursor: UUIDCursor = None) -> Item:
        return await store.list_runs(
            limit, parse_uuid(cursor) if cursor is not None else None
        )

    @router.get("/runs/{run_id}")
    async def get_run(run_id: str) -> Item:
        return await store.get_run(parse_uuid(run_id))

    return router

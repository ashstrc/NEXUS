"""Versioned asynchronous workflow admission, cancellation and history."""

from fastapi import APIRouter, Request, Response
from pydantic import ValidationError

from nexus.distributed_store import DistributedStore
from nexus.retry_policy import DistributedRequest
from nexus.wakeups import Wakeups
from nexus.workflow import ContractError, parse_uuid
from nexus.workflow_api import Limit, UUIDCursor, idempotency_key, request_json
from nexus.workflow_store import Item


def distributed_router(store: DistributedStore, wakeups: Wakeups) -> APIRouter:
    router = APIRouter(prefix="/v1/distributed-runs")

    @router.post("", status_code=202)
    async def submit(request: Request, response: Response) -> Item:
        value = await request_json(request)
        key = idempotency_key(request)
        try:
            body = DistributedRequest.model_validate(value)
        except ValidationError:
            raise ContractError("invalid_run_request") from None
        result, created = await store.submit(
            parse_uuid(body.version_id), key, body.policy
        )
        if created:
            await wakeups.publish(parse_uuid(str(result["id"])))
        response.status_code = 202 if created else 200
        response.headers["Location"] = f"/v1/distributed-runs/{result['id']}"
        return result

    @router.post("/{run_id}/cancel")
    async def cancel(run_id: str, request: Request) -> Item:
        if await request_json(request) != {}:
            raise ContractError("invalid_cancellation_request")
        return await store.cancel(parse_uuid(run_id))

    @router.get("")
    async def list_runs(limit: Limit = 20, cursor: UUIDCursor = None) -> Item:
        return await store.list_runs(
            limit, parse_uuid(cursor) if cursor is not None else None
        )

    @router.get("/{run_id}")
    async def get_run(run_id: str) -> Item:
        return await store.get_run(parse_uuid(run_id))

    return router

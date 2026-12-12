"""Versioned asynchronous workflow admission and read-only history."""

from fastapi import APIRouter, Request, Response

from nexus.distributed_store import DistributedStore
from nexus.wakeups import Wakeups
from nexus.workflow import parse_uuid
from nexus.workflow_api import Limit, UUIDCursor, run_request
from nexus.workflow_store import Item


def distributed_router(store: DistributedStore, wakeups: Wakeups) -> APIRouter:
    router = APIRouter(prefix="/v1/distributed-runs")

    @router.post("", status_code=202)
    async def submit(request: Request, response: Response) -> Item:
        version_id, key = await run_request(request)
        result, created = await store.submit(version_id, key)
        if created:
            await wakeups.publish(parse_uuid(str(result["id"])))
        response.status_code = 202 if created else 200
        response.headers["Location"] = f"/v1/distributed-runs/{result['id']}"
        return result

    @router.get("")
    async def list_runs(limit: Limit = 20, cursor: UUIDCursor = None) -> Item:
        return await store.list_runs(
            limit, parse_uuid(cursor) if cursor is not None else None
        )

    @router.get("/{run_id}")
    async def get_run(run_id: str) -> Item:
        return await store.get_run(parse_uuid(run_id))

    return router

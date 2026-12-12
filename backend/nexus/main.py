"""Local NEXUS M2 control plane."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nexus.config import Settings, load_settings
from nexus.distributed_api import distributed_router
from nexus.distributed_store import DistributedStore
from nexus.health import Readiness, readiness
from nexus.wakeups import Wakeups
from nexus.workflow import ContractError
from nexus.workflow_api import create_router
from nexus.workflow_store import WorkflowStore

VERSION = "0.3.0"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    store = WorkflowStore(settings)
    wakeups = Wakeups(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await wakeups.close()

    app = FastAPI(
        lifespan=lifespan,
        title="NEXUS",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(ContractError)
    async def contract_error(_: Request, exc: ContractError) -> JSONResponse:
        return JSONResponse({"error": exc.code}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_parameter(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": "invalid_parameter"}, status_code=422)

    @app.middleware("http")
    async def prevent_storage_caching(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if request.scope["path"].startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(create_router(store))
    app.include_router(distributed_router(DistributedStore(store), wakeups))

    @app.get("/healthz")
    async def healthz(response: Response) -> dict[str, str]:
        response.headers["Cache-Control"] = "no-store"
        return {"status": "alive"}

    @app.get("/readyz", responses={503: {"model": Readiness}})
    async def readyz(response: Response) -> Readiness:
        result = await readiness(settings)
        response.headers["Cache-Control"] = "no-store"
        if result.status == "unavailable":
            response.status_code = 503
        return result

    @app.get("/version")
    async def version(response: Response) -> dict[str, str]:
        response.headers["Cache-Control"] = "no-store"
        return {"service": "nexus-control-plane", "version": VERSION, "milestone": "M2"}

    return app

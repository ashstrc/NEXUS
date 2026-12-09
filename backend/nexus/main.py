"""Local NEXUS M0 control plane."""

from fastapi import FastAPI, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nexus.config import Settings, load_settings
from nexus.health import Readiness, readiness

VERSION = "0.1.0"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(
        title="NEXUS",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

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
        return {"service": "nexus-control-plane", "version": VERSION, "milestone": "M0"}

    return app

"""The version-one HTTP API: one generated route per action, sharing the CLI's documents."""

import asyncio
import logging
from dataclasses import replace

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from etl_craft.api.console import Console
from etl_craft.api.gateway import Gateway, GatewayMiddleware
from etl_craft.api.login import SIGN_IN, add_login_routes
from etl_craft.api.routes import add_action_routes
from etl_craft.api.ui_catalog import add_catalog_files
from etl_craft.api.ui_console import add_console_routes
from etl_craft.api.ui_headers import BrowserHeaders, protect
from etl_craft.api.ui_spa import add_spa_pages
from etl_craft.core.errors import (
    ConfirmationRequiredError,
    EtlCraftError,
    MetadataError,
    PermissionDeniedError,
    ResourceNotFoundError,
    ResumeChoiceRequiredError,
    UsageError,
)
from etl_craft.services.operations import OperationContext, to_json
from etl_craft.services.operations.actions import ACTIONS
from etl_craft.services.operations.metrics import scrape
from etl_craft.services.operations.models import Health
from etl_craft.services.operations.processes import NotReady, ReadinessProbe, probe

logger = logging.getLogger(__name__)


def create_app(
    ctx: OperationContext, *, gateway: Gateway | None = None, console: Console | None = None
) -> FastAPI:
    """Build routes without opening connections or starting the controller."""
    app = FastAPI(
        title="etl-craft",
        version="1",
        docs_url="/api/v1/docs",
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )

    @app.get("/metrics")
    def metrics() -> Response:
        result = scrape(ctx)
        return Response(result.body, result.status, headers={"Content-Type": result.content_type})

    ctx = replace(ctx, shutdown=None if gateway is None else gateway.stop)
    app.state.gateway = gateway
    app.add_middleware(GatewayMiddleware, ctx=ctx, gateway=gateway)

    readiness = ReadinessProbe(ctx, dedicated=gateway is not None)

    def answer(health: Health | NotReady) -> object:
        if isinstance(health, NotReady):
            return JSONResponse({"message": health.message}, 503)
        return to_json(health)

    @app.get("/health/live")
    async def live() -> object:
        return answer(probe(ctx))

    @app.get("/health/ready")
    async def ready() -> object:
        return answer(await asyncio.to_thread(readiness))

    app.add_api_route("/health", ready if gateway is not None else live, methods=["GET"])

    _add_error_handlers(app)
    app.add_middleware(BrowserHeaders)
    add_console_routes(app, ctx, console)
    add_catalog_files(app, ctx)
    add_login_routes(app, ctx)
    routed = frozenset(name for name, action in ACTIONS.items() if action.path is not None)
    add_action_routes(app, ctx, routed - SIGN_IN)
    add_spa_pages(app, ctx)  # last: its shell answers every /ui path the routes above do not
    return app


def _add_error_handlers(app: FastAPI) -> None:
    """Answer domain errors with their exit code, and Engine DB errors with 503."""

    @app.exception_handler(EtlCraftError)
    async def domain_error(request: Request, error: EtlCraftError) -> Response:
        status = (
            403
            if isinstance(error, PermissionDeniedError)
            else 400
            if isinstance(error, UsageError)
            else 404
            if isinstance(error, (MetadataError, ResourceNotFoundError))
            else 428
            if isinstance(error, ConfirmationRequiredError)
            else 409
        )
        body: dict[str, object] = {
            "error": type(error).__name__,
            "message": str(error),
            "exit_code": int(error.exit_code),
        }
        if isinstance(error, ConfirmationRequiredError):
            body["targets"] = list(error.targets)
        elif isinstance(error, ResumeChoiceRequiredError):
            body["pipeline_code"] = error.pipeline_code
            body["missed_ticks"] = list(error.missed_ticks)
        return JSONResponse(body, status_code=status)

    @app.exception_handler(SQLAlchemyError)
    async def storage_error(request: Request, error: SQLAlchemyError) -> Response:
        logger.error("Engine DB request failed: %s", type(error).__name__)
        return JSONResponse(
            {"error": "EngineDbError", "message": "Engine DB request failed; check the server log"},
            status_code=503,
        )

    @app.exception_handler(HTTPException)
    async def http_failure(request: Request, error: HTTPException) -> Response:
        if error.status_code == 307 and error.headers and "Location" in error.headers:
            return RedirectResponse(error.headers["Location"], 307)
        return JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, error: Exception) -> Response:
        # The HTTP process boundary records unexpected failures without exposing their details.
        logger.exception("HTTP request %s failed", getattr(request.state, "request_id", "unknown"))
        response = JSONResponse(
            {
                "error": "ServerError",
                "message": "Request failed; check the server log",
                "request_id": getattr(request.state, "request_id", "unknown"),
            },
            500,
        )

        protect(response.headers, getattr(request.state, "request_id", "unknown"))
        return response

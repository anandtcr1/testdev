"""FastAPI application."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import api_router
from app.auth.accounts import ensure_admin
from app.config import get_settings
from app.db import get_session_factory
from app.logging_setup import configure_logging
from app.storage import get_storage

LOG = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    if get_settings().auth_enabled:
        try:
            with get_session_factory()() as session:
                ensure_admin(session)
        except Exception as exc:  # noqa: BLE001 - e.g. migrations not applied yet
            LOG.error("Could not check the local administrator account: %s", exc)
    if get_settings().s3_init_on_startup:
        try:
            get_storage().ensure_bucket()
        except Exception as exc:  # noqa: BLE001 - health endpoint will report it
            LOG.error("Object storage not reachable at startup: %s", exc)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="SatelliteImageClassifier API",
        version="1.0.0",
        description=(
            "Works out which country or countries a satellite image covers. "
            "All geometries are GeoJSON in WGS84 (EPSG:4326)."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        LOG.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    return app


app = create_app()

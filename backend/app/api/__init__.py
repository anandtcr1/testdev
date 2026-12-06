"""API v1 routers."""

from fastapi import APIRouter, Depends

from app.api import auth, countries, events, health, images, map_config, users, watcher
from app.api.deps import require_auth

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)  # /auth/config is public; /auth/me checks the token itself
api_router.include_router(images.router, dependencies=[Depends(require_auth)])
api_router.include_router(countries.router, dependencies=[Depends(require_auth)])
api_router.include_router(watcher.router, dependencies=[Depends(require_auth)])
api_router.include_router(map_config.router, dependencies=[Depends(require_auth)])
api_router.include_router(events.router, dependencies=[Depends(require_auth)])
api_router.include_router(users.router, dependencies=[Depends(require_auth)])

"""/api/v1/watcher – folder watcher status and on-demand rescan."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_role
from app.auth.user import User
from app.config import get_settings
from app.db import get_session
from app.models import WATCHER_STATE_ID, Image, ImageSource, ImageStatus, WatcherState
from app.schemas.watcher import RescanResponse, WatcherStatus

router = APIRouter(prefix="/watcher", tags=["watcher"])
SessionDep = Annotated[Session, Depends(get_session)]

HEARTBEAT_TIMEOUT = timedelta(seconds=30)


@router.get("/status", response_model=WatcherStatus, summary="Folder watcher status")
def watcher_status(session: SessionDep) -> WatcherStatus:
    state = session.get(WatcherState, WATCHER_STATE_ID)
    settings = get_settings()
    counts = {s.value: 0 for s in ImageStatus}
    for st, n in session.execute(
        select(Image.status, func.count()).where(Image.source == ImageSource.FOLDER).group_by(Image.status)
    ).all():
        counts[st.value] = n
    running = bool(state and state.heartbeat_at and datetime.now(UTC) - state.heartbeat_at < HEARTBEAT_TIMEOUT)
    return WatcherStatus(
        watch_folder=(state.watch_folder if state else None) or str(settings.watch_folder),
        mode=(state.mode if state else None) or settings.watch_mode,
        post_process_action=(state.post_process_action if state else None) or settings.post_process_action,
        running=running,
        available=bool(state and state.folder_available and running),
        last_scan_at=state.last_scan_at if state else None,
        last_error=state.last_error if state else None,
        last_error_at=state.last_error_at if state else None,
        files_seen=state.files_seen if state else 0,
        files_queued=state.files_queued if state else 0,
        files_pending=state.files_pending if state else 0,
        rescan_requested_at=state.rescan_requested_at if state else None,
        started_at=state.started_at if state else None,
        heartbeat_at=state.heartbeat_at if state else None,
        counts=counts,
    )


@router.post(
    "/rescan",
    response_model=RescanResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask the watcher to run a full rescan now",
)
def request_rescan(session: SessionDep, _user: Annotated[User, Depends(require_role("operator"))]) -> RescanResponse:
    now = datetime.now(UTC)
    state = session.get(WatcherState, WATCHER_STATE_ID)
    if state is None:
        state = WatcherState(id=WATCHER_STATE_ID)
        session.add(state)
    state.rescan_requested_at = now
    session.commit()
    return RescanResponse(requested_at=now)

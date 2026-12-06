"""/api/v1/images – list, detail, file, preview, upload, confirm, reprocess."""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from shapely.geometry import shape
from shapely.validation import make_valid
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_enqueue, get_storage, require_role
from app.auth.user import User
from app.config import get_settings
from app.db import get_session
from app.events.outbox import IMAGE_LOCATED, record_event
from app.ingest import InvalidImageError, ingest_file
from app.ingest.sidecars import Sidecar, match_sidecars
from app.ingest.service import Enqueue
from app.models import Image, ImageCountry, ImageSource, ImageStatus, LocationMethod
from app.schemas.image import (
    ConfirmRequest,
    ImageList,
    ImageResult,
    UploadItem,
    UploadResponse,
    to_result,
)
from app.services.pipeline import apply_location
from app.services.preview import make_preview
from app.storage import ObjectStorage, preview_key

LOG = logging.getLogger(__name__)
router = APIRouter(prefix="/images", tags=["images"])
OperatorDep = Annotated[User, Depends(require_role("operator"))]

SessionDep = Annotated[Session, Depends(get_session)]
StorageDep = Annotated[ObjectStorage, Depends(get_storage)]


def _get_image(session: Session, image_id: uuid.UUID) -> Image:
    image = session.get(Image, image_id)
    if image is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Image not found")
    return image


def country_filter(code: str):  # type: ignore[no-untyped-def]
    code = code.strip().upper()
    column = ImageCountry.iso_a2 if len(code) == 2 else ImageCountry.iso_a3
    return exists().where(ImageCountry.image_id == Image.id, column == code)


@router.get("", response_model=ImageList, summary="List images (filterable, paginated)")
def list_images(
    session: SessionDep,
    country: Annotated[str | None, Query(description="ISO alpha-2 or alpha-3 code", min_length=2, max_length=3)] = None,
    status_: Annotated[list[ImageStatus] | None, Query(alias="status", description="Repeat for several")] = None,
    method: Annotated[list[LocationMethod] | None, Query()] = None,
    source: Annotated[ImageSource | None, Query()] = None,
    date_from: Annotated[datetime | None, Query(alias="dateFrom", description="detectedAt >= (ISO 8601)")] = None,
    date_to: Annotated[datetime | None, Query(alias="dateTo", description="detectedAt < (ISO 8601)")] = None,
    updated_since: Annotated[
        datetime | None, Query(alias="updatedSince", description="updatedAt >= (for polling changes)")
    ] = None,
    q: Annotated[str | None, Query(description="Search in filename / source path")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=500)] = 50,
) -> ImageList:
    conditions = []
    if country:
        conditions.append(country_filter(country))
    if status_:
        conditions.append(Image.status.in_([s.value for s in status_]))
    if method:
        conditions.append(Image.method.in_([m.value for m in method]))
    if source:
        conditions.append(Image.source == source)
    if date_from:
        conditions.append(Image.detected_at >= date_from)
    if date_to:
        conditions.append(Image.detected_at < date_to)
    if updated_since:
        conditions.append(Image.updated_at >= updated_since)
    if q:
        like = f"%{q}%"
        conditions.append(or_(Image.original_filename.ilike(like), Image.source_path.ilike(like)))

    total = session.scalar(select(func.count()).select_from(Image).where(*conditions)) or 0
    images = session.scalars(
        select(Image)
        .where(*conditions)
        .order_by(Image.detected_at.desc(), Image.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return ImageList(items=[to_result(i) for i in images], total=total, page=page, page_size=page_size)


@router.get("/{image_id}", response_model=ImageResult, summary="Full result for one image")
def get_image(image_id: uuid.UUID, session: SessionDep) -> ImageResult:
    return to_result(_get_image(session, image_id))


@router.get(
    "/{image_id}/file",
    summary="Original image file",
    description="Streams the original file. With `redirect=true`, responds 307 to a presigned storage URL instead.",
    responses={200: {"content": {"application/octet-stream": {}}}, 307: {"description": "Redirect to presigned URL"}},
)
def get_image_file(
    image_id: uuid.UUID,
    session: SessionDep,
    storage: StorageDep,
    redirect: bool = False,
    download: bool = False,
) -> Response:
    image = _get_image(session, image_id)
    if redirect:
        return RedirectResponse(storage.presigned_url(image.storage_key, filename=image.original_filename), 307)
    disposition = "attachment" if download else "inline"
    body = storage.open_stream(image.storage_key)
    return StreamingResponse(
        iter(lambda: body.read(1024 * 1024), b""),
        media_type=image.mime_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{image.original_filename}"',
            "Content-Length": str(image.file_size),
        },
    )


@router.get(
    "/{image_id}/preview",
    summary="PNG preview (max 1024 px), works for GeoTIFF/JP2 too",
    responses={200: {"content": {"image/png": {}}}},
)
def get_image_preview(image_id: uuid.UUID, session: SessionDep, storage: StorageDep) -> Response:
    image = _get_image(session, image_id)
    key = preview_key(image.file_hash)
    if storage.exists(key):
        png = storage.get_bytes(key)
    else:
        try:
            png = make_preview(storage.get_bytes(image.storage_key), image.mime_type)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Preview failed for %s: %s", image_id, exc)
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Preview not available for this image") from exc
        storage.put_bytes(png, key, "image/png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.post(
    "",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Manual upload (multipart, one or more files in field `files`)",
    responses={422: {"model": UploadResponse, "description": "No file was accepted"}},
)
def upload_images(
    session: SessionDep,
    storage: StorageDep,
    enqueue: Annotated[Enqueue, Depends(get_enqueue)],
    files: Annotated[list[UploadFile], File(description="Image files, plus any georeferencing files")],
    _user: OperatorDep,
) -> Response | UploadResponse:
    """Images are ingested one by one. Georeferencing files (world files, .prj, .aux.xml, .RPB,
    _RPC.TXT, .IMD) are attached to the image of the same name uploaded with them."""
    settings = get_settings()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    items: list[UploadItem] = []
    with tempfile.TemporaryDirectory(prefix="sic-upload-") as tmp:
        saved: dict[str, Path] = {}
        for index, upload in enumerate(files):
            filename = Path(upload.filename or "upload").name
            if filename in saved:  # same name twice in one request: keep both
                filename = f"{Path(filename).stem}_{index}{Path(filename).suffix}"
            folder = Path(tmp) / str(index)
            folder.mkdir()
            local = folder / filename
            try:
                with local.open("wb") as fh:
                    shutil.copyfileobj(upload.file, fh, 1024 * 1024)
            finally:
                upload.file.close()
            if local.stat().st_size > max_bytes:
                items.append(
                    UploadItem(filename=filename, accepted=False, error=f"file exceeds MAX_UPLOAD_MB ({settings.max_upload_mb} MB)")
                )
                continue
            saved[filename] = local

        images = [n for n in saved if Path(n).suffix.lower() in settings.watch_extension_set]
        others = [n for n in saved if n not in images]
        attached: dict[str, list[Sidecar]] = {}
        claimed: dict[str, str] = {}
        for name in images:
            for kind, other in match_sidecars(name, [o for o in others if o not in claimed]).items():
                attached.setdefault(name, []).append(Sidecar(kind, saved[other]))
                claimed[other] = name

        for name in images:
            try:
                result = ingest_file(
                    session,
                    storage,
                    local_path=saved[name],
                    original_filename=name,
                    source=ImageSource.UPLOAD,
                    enqueue=enqueue,
                    sidecars=attached.get(name, []),
                )
            except InvalidImageError as exc:
                session.rollback()
                items.append(UploadItem(filename=name, accepted=False, error=str(exc)))
                for sidecar in attached.get(name, []):
                    items.append(UploadItem(filename=sidecar.path.name, accepted=False, error=f"its image {name} was rejected"))
                continue
            for filename in [name, *(s.path.name for s in attached.get(name, []))]:
                items.append(
                    UploadItem(
                        filename=filename,
                        accepted=True,
                        image_id=result.image_id,
                        status=result.status,
                        duplicate_of=result.duplicate_of,
                    )
                )
        for name in others:
            if name not in claimed:
                items.append(
                    UploadItem(
                        filename=name,
                        accepted=False,
                        error=f"extension '{Path(name).suffix.lower() or '(none)'}' is not allowed "
                        "(georeferencing files are accepted together with the image of the same name)",
                    )
                )
    response = UploadResponse(items=items)
    if not any(i.accepted for i in items):
        return JSONResponse(response.model_dump(mode="json", by_alias=True), status_code=422)
    return response


@router.post("/{image_id}/confirm", response_model=ImageResult, summary="Manually set the location (operator)")
def confirm_location(
    image_id: uuid.UUID, body: ConfirmRequest, session: SessionDep, user: OperatorDep
) -> ImageResult:
    image = _get_image(session, image_id)
    if image.status is ImageStatus.DUPLICATE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Image is a duplicate of {image.duplicate_of}; confirm that one")
    try:
        geom = shape(body.geometry)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Invalid GeoJSON geometry: {exc}") from exc
    minx, miny, maxx, maxy = geom.bounds
    if geom.is_empty or minx < -180 or maxx > 180 or miny < -90 or maxy > 90:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Coordinates must be WGS84 lon/lat")
    if not geom.is_valid:
        geom = make_valid(geom)
    apply_location(
        session,
        image,
        geom,
        LocationMethod.MANUAL,
        1.0,
        get_settings().review_confidence_threshold,
        "Confirmed by a user" if user.username == "anonymous" else f"Confirmed by {user.display_name} ({user.username})",
    )
    image.status = ImageStatus.COMPLETED  # a human confirmation is final, even offshore
    record_event(session, IMAGE_LOCATED, image)
    session.commit()
    session.refresh(image)
    return to_result(image)


@router.post(
    "/{image_id}/reprocess",
    response_model=ImageResult,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run the pipeline again",
)
def reprocess_image(
    image_id: uuid.UUID,
    session: SessionDep,
    enqueue: Annotated[Enqueue, Depends(get_enqueue)],
    _user: OperatorDep,
) -> ImageResult:
    image = _get_image(session, image_id)
    if image.status is ImageStatus.DUPLICATE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Image is a duplicate of {image.duplicate_of}; reprocess that one")
    image.status = ImageStatus.DETECTED
    image.error_message = None
    session.commit()
    enqueue(image.id)
    session.refresh(image)
    return to_result(image)

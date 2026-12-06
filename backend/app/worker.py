"""Celery application and the pipeline task (shared by folder ingest and uploads)."""

from __future__ import annotations

import logging
import uuid

from celery import Celery
from celery.signals import setup_logging

from app.config import get_settings
from app.db import get_session_factory
from app.logging_setup import configure_logging
from app.services.pipeline import mark_failed, run_pipeline
from app.storage import get_storage

LOG = logging.getLogger(__name__)

settings = get_settings()
celery_app = Celery("satellite_image_classifier", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,  # a crashed worker leaves the task in the queue
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=30 * 60,
    task_soft_time_limit=25 * 60,
    result_expires=24 * 3600,
    broker_connection_retry_on_startup=True,
    task_default_queue="pipeline",
)


@setup_logging.connect
def _setup_logging(**_: object) -> None:
    configure_logging()


@celery_app.task(name="pipeline.process_image")
def process_image_task(image_id: str) -> str | None:
    """Run the location pipeline for one image; failures set status "failed" + error_message."""
    session = get_session_factory()()
    uid = uuid.UUID(image_id)
    try:
        status = run_pipeline(session, get_storage(), uid)
        return status.value if status else None
    except Exception as exc:
        LOG.exception("Pipeline failed for image %s", image_id)
        mark_failed(session, uid, f"{type(exc).__name__}: {exc}")
        return "failed"
    finally:
        session.close()

"""Consistent logging configuration for every process (api, worker, watcher)."""

from __future__ import annotations

import logging

from app.config import get_settings


def configure_logging() -> None:
    level = get_settings().log_level.upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        force=True,
    )
    for noisy in ("botocore", "boto3", "urllib3", "s3transfer", "watchdog", "rasterio"):
        logging.getLogger(noisy).setLevel(max(logging.getLevelName(level), logging.WARNING))

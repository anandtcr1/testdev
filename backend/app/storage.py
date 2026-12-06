"""Object storage behind a tiny interface, implemented with boto3 for any S3-compatible service.

Keys are content-addressed (`images/ab/<sha256><ext>`), so storing a duplicate is a no-op and
duplicates share one object.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from app.config import Settings, get_settings

LOG = logging.getLogger(__name__)


def image_key(sha256: str, extension: str) -> str:
    return f"images/{sha256[:2]}/{sha256}{extension.lower()}"


def sidecar_key(sha256: str, name: str) -> str:
    """Content-addressed key for a sidecar file; keeps its extension (e.g. "_RPC.TXT")."""
    lower = name.lower()
    suffix = next((s for s in (".aux.xml", "_rpc.txt") if lower.endswith(s)), Path(lower).suffix)
    return f"sidecars/{sha256[:2]}/{sha256}{suffix}"


def preview_key(sha256: str) -> str:
    return f"previews/{sha256[:2]}/{sha256}.png"


class ObjectStorage(Protocol):
    def ensure_bucket(self) -> None: ...
    def exists(self, key: str) -> bool: ...
    def put_file(self, path: Path, key: str, content_type: str) -> None: ...
    def put_bytes(self, data: bytes, key: str, content_type: str) -> None: ...
    def get_bytes(self, key: str) -> bytes: ...
    def open_stream(self, key: str) -> BinaryIO: ...
    def presigned_url(self, key: str, expires_seconds: int = 3600, filename: str | None = None) -> str: ...
    def ping(self) -> None: ...


class S3Storage:
    """boto3 implementation (MinIO, SeaweedFS, AWS S3, ...)."""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        common = {
            "aws_access_key_id": settings.s3_access_key,
            "aws_secret_access_key": settings.s3_secret_key,
            "region_name": settings.s3_region,
            "config": Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
        }
        self._client = boto3.client("s3", endpoint_url=settings.s3_endpoint_url, **common)
        public = settings.s3_public_endpoint_url or settings.s3_endpoint_url
        self._public_client = boto3.client("s3", endpoint_url=public, **common)

    def ensure_bucket(self) -> None:
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except ClientError:
            LOG.info("Creating bucket %s", self.bucket)
            self._client.create_bucket(Bucket=self.bucket)

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def put_file(self, path: Path, key: str, content_type: str) -> None:
        self._client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": content_type})

    def put_bytes(self, data: bytes, key: str, content_type: str) -> None:
        self._client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get_bytes(self, key: str) -> bytes:
        return self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def open_stream(self, key: str) -> BinaryIO:
        return self._client.get_object(Bucket=self.bucket, Key=key)["Body"]

    def presigned_url(self, key: str, expires_seconds: int = 3600, filename: str | None = None) -> str:
        params: dict[str, str] = {"Bucket": self.bucket, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = f'inline; filename="{filename}"'
        return self._public_client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_seconds)

    def ping(self) -> None:
        self._client.head_bucket(Bucket=self.bucket)


@lru_cache
def get_storage() -> ObjectStorage:
    return S3Storage(get_settings())

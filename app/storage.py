"""Capture storage behind a four-method interface.

The deployed web host has no persistent disk, so production uses an
S3-compatible bucket (Cloudflare R2, or Supabase Storage's S3 endpoint).
Local development writes to a folder. STORAGE_BACKEND selects which.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .config import ConfigError, Settings, get_settings


class StorageError(RuntimeError):
    """A capture could not be stored or fetched. The message is safe to show a player."""


class Storage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def part(self, key: str, first: int, last: int) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise StorageError("storage key escapes the storage folder")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise StorageError(f"capture file is missing: {key}") from exc

    def part(self, key: str, first: int, last: int) -> bytes:
        """The bytes from first to last, both included: a video is sent piece by piece."""
        try:
            with self._path(key).open("rb") as file:
                file.seek(first)
                return file.read(last - first + 1)
        except FileNotFoundError as exc:
            raise StorageError(f"capture file is missing: {key}") from exc

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3Storage:
    """Any S3-compatible bucket. boto3 is imported only when this backend is used."""

    def __init__(self, settings: Settings):
        missing = [
            name for name, value in (
                ("S3_ENDPOINT_URL", settings.s3_endpoint_url),
                ("S3_BUCKET", settings.s3_bucket),
                ("S3_ACCESS_KEY_ID", settings.s3_access_key_id),
                ("S3_SECRET_ACCESS_KEY", settings.s3_secret_access_key),
            ) if not value
        ]
        if missing:
            raise ConfigError("STORAGE_BACKEND=s3 needs: " + ", ".join(missing))
        if not settings.s3_endpoint_url.startswith(("https://", "http://")):
            raise ConfigError("S3_ENDPOINT_URL must start with https://")
        import boto3  # noqa: PLC0415 - deliberate lazy import
        from botocore.config import Config  # noqa: PLC0415
        from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415

        self._errors = (BotoCoreError, ClientError)
        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url.rstrip("/"),
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            region_name=settings.s3_region or "auto",
            config=Config(
                signature_version="s3v4",
                # Path-style (endpoint/bucket/key) is what Supabase requires and R2 accepts.
                s3={"addressing_style": "path"},
                # Recent boto3 adds CRC checksum trailers to every upload by default.
                # Several S3-compatible stores reject them; send them only when required.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                connect_timeout=10, read_timeout=60,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    def _fail(self, action: str, key: str, exc: Exception) -> StorageError:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") or type(exc).__name__
        hints = {
            "NoSuchBucket": "the bucket named in S3_BUCKET does not exist",
            "AccessDenied": "the access key is not allowed to do this; it needs object read and write on the bucket",
            "InvalidAccessKeyId": "S3_ACCESS_KEY_ID is not recognised",
            "SignatureDoesNotMatch": "S3_SECRET_ACCESS_KEY does not match the access key",
            "EndpointConnectionError": "S3_ENDPOINT_URL could not be reached",
            "ConnectTimeoutError": "S3_ENDPOINT_URL did not answer",
        }
        return StorageError(f"Picture storage could not {action} ({code}: {hints.get(code, 'see /status')}).")

    def put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        except self._errors as exc:
            raise self._fail("save a picture", key, exc) from exc

    def get(self, key: str) -> bytes:
        return self._read(key)

    def part(self, key: str, first: int, last: int) -> bytes:
        return self._read(key, Range=f"bytes={first}-{last}")

    def _read(self, key: str, **extra: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key, **extra)["Body"].read()
        except self._errors as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                raise StorageError(f"capture file is missing: {key}") from exc
            raise self._fail("fetch a picture", key, exc) from exc

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except self._errors as exc:
            raise self._fail("delete a picture", key, exc) from exc


def get_storage() -> Storage:
    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalStorage(settings.storage_local_dir)
    if settings.storage_backend == "s3":
        return S3Storage(settings)
    raise ConfigError(f"STORAGE_BACKEND must be 'local' or 's3', not '{settings.storage_backend}'.")

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional
import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config.settings import settings

logger = logging.getLogger(__name__)


class StorageServiceError(Exception):
    """Sanitized exception for storage operations (never includes credentials or endpoints)."""
    pass


class StorageService:
    """
    Portable object storage adapter supporting:
    - S3-compatible private buckets via Boto3 (Neon Object Storage, Cloudflare R2, AWS S3, etc.)
    - Local disk storage for automated tests and offline development.
    """

    def __init__(
        self,
        storage_mode: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
        region_name: Optional[str] = None,
        bucket_name: Optional[str] = None,
        s3_client: Optional[Any] = None,
    ):
        raw_mode = (storage_mode or settings.STORAGE_MODE or "local").strip().lower()
        self.mode = raw_mode if raw_mode in ("s3", "local") else "local"
        self.endpoint_url = (endpoint_url if endpoint_url is not None else settings.AWS_ENDPOINT_URL_S3).strip().rstrip("/")
        self.access_key_id = (access_key_id if access_key_id is not None else settings.AWS_ACCESS_KEY_ID).strip()
        self.secret_access_key = (secret_access_key if secret_access_key is not None else settings.AWS_SECRET_ACCESS_KEY).strip()
        self.region_name = (region_name if region_name is not None else settings.AWS_REGION).strip() or "us-east-2"
        self.bucket_name = (bucket_name if bucket_name is not None else settings.S3_BUCKET_NAME).strip()
        self.local_dir = settings.STORAGE_DIR
        self._s3_client = s3_client

    def is_s3_mode(self) -> bool:
        return self.mode == "s3"

    def _get_s3_client(self) -> Any:
        if self._s3_client is not None:
            return self._s3_client

        if not self.endpoint_url or not self.access_key_id or not self.secret_access_key or not self.bucket_name:
            logger.error(
                "S3 storage configuration incomplete: has_endpoint=%s has_key_id=%s has_secret=%s has_bucket=%s",
                bool(self.endpoint_url),
                bool(self.access_key_id),
                bool(self.secret_access_key),
                bool(self.bucket_name),
            )
            raise StorageServiceError("Object storage is not properly configured on the server.")

        try:
            self._s3_client = boto3.client(
                "s3",
                endpoint_url=self.endpoint_url,
                region_name=self.region_name,
                aws_access_key_id=self.access_key_id,
                aws_secret_access_key=self.secret_access_key,
                config=Config(
                    s3={"addressing_style": "path"},
                    signature_version="s3v4",
                    connect_timeout=10,
                    read_timeout=30,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
        except (ValueError, BotoCoreError, ClientError) as exc:
            logger.error(
                "S3 client initialization failed: error_type=%s endpoint_has_quotes=%s endpoint_starts_https=%s",
                type(exc).__name__,
                self.endpoint_url.startswith(('"', "'")) or self.endpoint_url.endswith(('"', "'")),
                self.endpoint_url.startswith("https://"),
            )
            raise StorageServiceError("Object storage client configuration is invalid.")
        return self._s3_client

    @staticmethod
    def _validate_object_path(object_path: str) -> str:
        """
        Validate and normalize storage object keys to prevent path traversal,
        null bytes, or unsafe characters.
        """
        if not object_path or "\x00" in object_path:
            raise StorageServiceError("Invalid storage object path.")

        normalized = object_path.replace("\\", "/").lstrip("/")
        parts = [p for p in normalized.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise StorageServiceError("Invalid storage object path.")

        safe_key = "/".join(parts)
        if not re.match(r"^[A-Za-z0-9._\- /]+$", safe_key):
            # Strip unexpected characters while retaining safe key structure
            safe_parts = [re.sub(r"[^A-Za-z0-9._\- ]", "_", p) for p in parts]
            safe_key = "/".join(safe_parts)
        return safe_key

    def _resolve_local_path(self, safe_key: str) -> Path:
        base = self.local_dir.resolve()
        candidate = (base / safe_key).resolve()
        if not str(candidate).startswith(str(base) + os.sep) and candidate != base:
            raise StorageServiceError("Invalid storage object path.")
        return candidate

    def get_original_object_path(self, dataset_id: str, filename: str) -> str:
        """Deterministic object key for original dataset upload file."""
        safe_id = re.sub(r"[^A-Za-z0-9_\-]", "", str(dataset_id))
        safe_filename = os.path.basename(filename).replace("\\", "_").replace("/", "_")
        return self._validate_object_path(f"datasets/{safe_id}/original/{safe_filename}")

    def get_version_object_path(self, dataset_id: str, version_number: int) -> str:
        """Deterministic object key for versioned Parquet dataset file."""
        safe_id = re.sub(r"[^A-Za-z0-9_\-]", "", str(dataset_id))
        return self._validate_object_path(f"datasets/{safe_id}/versions/v{int(version_number)}.parquet")

    # --- Synchronous Storage Operations ---

    def upload_bytes_sync(
        self,
        object_path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Synchronously upload raw bytes to private S3 object storage or local disk."""
        clean_path = self._validate_object_path(object_path)

        if self.is_s3_mode():
            client = self._get_s3_client()
            try:
                client.put_object(
                    Bucket=self.bucket_name,
                    Key=clean_path,
                    Body=data,
                    ContentType=content_type,
                )
                return clean_path
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "Unknown")
                http_status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                logger.error("S3 put_object failed: code=%s http_status=%s", code, http_status)
                if code in ("QuotaExceeded", "EntityTooLarge", "InsufficientStorage"):
                    raise StorageServiceError("Object storage capacity limit reached.")
                raise StorageServiceError("Failed to upload file to object storage.")
            except BotoCoreError as exc:
                logger.error("S3 put_object network/core error: error_type=%s", type(exc).__name__)
                raise StorageServiceError("Network error while uploading to object storage.")
        else:
            local_path = self._resolve_local_path(clean_path)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            with open(local_path, "wb") as f:
                f.write(data)
            return clean_path

    def download_bytes_sync(self, object_path: str) -> bytes:
        """Synchronously download raw bytes from private S3 object storage or local disk."""
        clean_path = self._validate_object_path(object_path)

        if self.is_s3_mode():
            client = self._get_s3_client()
            try:
                resp = client.get_object(Bucket=self.bucket_name, Key=clean_path)
                body = resp["Body"]
                return body.read()
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "Unknown")
                http_status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                logger.error("S3 get_object failed: code=%s http_status=%s", code, http_status)
                if http_status == 404 or code in ("NoSuchKey", "404", "NotFound"):
                    raise StorageServiceError("Requested dataset file was not found in storage.")
                raise StorageServiceError("Failed to retrieve file from object storage.")
            except BotoCoreError as exc:
                logger.error("S3 get_object network/core error: error_type=%s", type(exc).__name__)
                raise StorageServiceError("Network error while downloading from object storage.")
        else:
            local_path = self._resolve_local_path(clean_path)
            if not local_path.exists():
                raise StorageServiceError("Local dataset file not found on disk.")
            with open(local_path, "rb") as f:
                return f.read()

    def delete_object_sync(self, object_path: str) -> bool:
        """Synchronously delete an object from private S3 storage or local disk."""
        clean_path = self._validate_object_path(object_path)

        if self.is_s3_mode():
            client = self._get_s3_client()
            try:
                client.delete_object(Bucket=self.bucket_name, Key=clean_path)
                return True
            except (ClientError, BotoCoreError):
                return False
        else:
            local_path = self._resolve_local_path(clean_path)
            if local_path.exists():
                try:
                    local_path.unlink()
                    return True
                except OSError:
                    return False
            return False

    def delete_dataset_namespace_sync(self, dataset_id: str) -> bool:
        """Synchronously delete all storage objects under a dataset namespace."""
        safe_id = re.sub(r"[^A-Za-z0-9_\-]", "", str(dataset_id))
        if not safe_id:
            return False

        if self.is_s3_mode():
            client = self._get_s3_client()
            prefix = f"datasets/{safe_id}/"
            try:
                continuation = None
                while True:
                    kwargs = {"Bucket": self.bucket_name, "Prefix": prefix, "MaxKeys": 1000}
                    if continuation:
                        kwargs["ContinuationToken"] = continuation
                    resp = client.list_objects_v2(**kwargs)
                    contents = resp.get("Contents", [])
                    for item in contents:
                        key = item.get("Key")
                        if key:
                            client.delete_object(Bucket=self.bucket_name, Key=key)
                    if resp.get("IsTruncated") and resp.get("NextContinuationToken"):
                        continuation = resp["NextContinuationToken"]
                    else:
                        break
                return True
            except (ClientError, BotoCoreError):
                return False
        else:
            import shutil
            dataset_dir = self._resolve_local_path(f"datasets/{safe_id}")
            if dataset_dir.exists():
                shutil.rmtree(dataset_dir, ignore_errors=True)
            return True

    # --- Asynchronous Storage Operations (non-blocking thread offload for Boto3) ---

    async def upload_bytes(
        self,
        object_path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        return await asyncio.to_thread(self.upload_bytes_sync, object_path, data, content_type)

    async def download_bytes(self, object_path: str) -> bytes:
        return await asyncio.to_thread(self.download_bytes_sync, object_path)

    async def delete_object(self, object_path: str) -> bool:
        return await asyncio.to_thread(self.delete_object_sync, object_path)

    async def delete_dataset_namespace(self, dataset_id: str) -> bool:
        return await asyncio.to_thread(self.delete_dataset_namespace_sync, dataset_id)


storage_service = StorageService()

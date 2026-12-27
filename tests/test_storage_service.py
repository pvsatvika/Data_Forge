import io
import pytest
from botocore.exceptions import ClientError

from app.storage.service import StorageService, StorageServiceError


class FakeS3Client:
    """In-memory mock matching Boto3 S3 client contract for isolated storage tests."""

    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType="application/octet-stream"):
        self.objects[(Bucket, Key)] = Body
        return {"ETag": "mock-etag"}

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                "GetObject",
            )
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)
        return {}

    def list_objects_v2(self, Bucket, Prefix="", MaxKeys=1000, ContinuationToken=None):
        contents = [{"Key": k} for (b, k) in self.objects if b == Bucket and k.startswith(Prefix)]
        return {"Contents": contents, "IsTruncated": False}


def test_storage_service_local_sync(tmp_path):
    storage = StorageService(storage_mode="local")
    storage.local_dir = tmp_path

    orig_path = storage.get_original_object_path("ds_123", "test_file.csv")
    assert orig_path == "datasets/ds_123/original/test_file.csv"

    ver_path = storage.get_version_object_path("ds_123", 1)
    assert ver_path == "datasets/ds_123/versions/v1.parquet"

    sample_data = b"col1,col2\nval1,val2\n"
    stored_key = storage.upload_bytes_sync(orig_path, sample_data, content_type="text/csv")
    assert stored_key == orig_path

    assert storage.download_bytes_sync(orig_path) == sample_data
    assert storage.delete_object_sync(orig_path) is True

    with pytest.raises(StorageServiceError):
        storage.download_bytes_sync(orig_path)


@pytest.mark.asyncio
async def test_storage_service_local_async(tmp_path):
    storage = StorageService(storage_mode="local")
    storage.local_dir = tmp_path

    path_key = "datasets/ds_async/original/data.csv"
    sample_data = b"a,b,c\n1,2,3\n"

    assert await storage.upload_bytes(path_key, sample_data) == path_key
    assert await storage.download_bytes(path_key) == sample_data
    assert await storage.delete_object(path_key) is True


def test_storage_service_s3_sync_roundtrip():
    fake_s3 = FakeS3Client()
    storage = StorageService(
        storage_mode="s3",
        endpoint_url="https://mock.storage.us-east-2.aws.neon.tech",
        access_key_id="mock_key",
        secret_access_key="mock_secret",
        region_name="us-east-2",
        bucket_name="data-forge-datasets",
        s3_client=fake_s3,
    )
    assert storage.is_s3_mode() is True

    sample_bytes = b"private_s3_content"
    key = storage.upload_bytes_sync("datasets/ds_s3/original/file.csv", sample_bytes, content_type="text/csv")
    assert key == "datasets/ds_s3/original/file.csv"
    assert storage.download_bytes_sync(key) == sample_bytes

    with pytest.raises(StorageServiceError):
        storage.download_bytes_sync("datasets/ds_s3/missing.csv")

    assert storage.delete_object_sync(key) is True
    with pytest.raises(StorageServiceError):
        storage.download_bytes_sync(key)

    storage.upload_bytes_sync("datasets/ds_s3/versions/v0.parquet", b"v0")
    storage.upload_bytes_sync("datasets/ds_s3/versions/v1.parquet", b"v1")
    assert storage.delete_dataset_namespace_sync("ds_s3") is True
    assert len(fake_s3.objects) == 0


@pytest.mark.asyncio
async def test_storage_service_s3_async_and_sanitized_errors():
    fake_s3 = FakeS3Client()
    storage = StorageService(
        storage_mode="s3",
        endpoint_url="https://secret-endpoint.example",
        access_key_id="secret_access_key_should_not_leak",
        secret_access_key="secret_value_should_not_leak",
        region_name="us-east-2",
        bucket_name="data-forge-datasets",
        s3_client=fake_s3,
    )

    assert await storage.upload_bytes("datasets/ds_a/original/f.csv", b"hello") == "datasets/ds_a/original/f.csv"
    assert await storage.download_bytes("datasets/ds_a/original/f.csv") == b"hello"
    assert await storage.delete_object("datasets/ds_a/original/f.csv") is True

    # Missing config fails without leaking credentials
    unconfigured = StorageService(
        storage_mode="s3",
        endpoint_url="",
        access_key_id="",
        secret_access_key="",
        bucket_name="data-forge-datasets",
    )
    with pytest.raises(StorageServiceError) as exc_info:
        unconfigured.upload_bytes_sync("datasets/ds_x/original/a.csv", b"data")
    assert "not properly configured" in str(exc_info.value).lower()


def test_storage_service_rejects_path_traversal(tmp_path):
    storage = StorageService(storage_mode="local")
    storage.local_dir = tmp_path

    for bad_key in ("../etc/passwd", "datasets/../../secret.env", "a\x00b.csv"):
        with pytest.raises(StorageServiceError):
            storage.upload_bytes_sync(bad_key, b"bad")


def test_storage_service_quoted_or_invalid_endpoint_raises_sanitized_error(caplog):
    bad_endpoint = '"https://sensitive-endpoint.storage.us-east-2.aws.neon.tech"'
    storage = StorageService(
        storage_mode="s3",
        endpoint_url=bad_endpoint,
        access_key_id="super_secret_access_key_id",
        secret_access_key="super_secret_access_key_value",
        region_name="us-east-2",
        bucket_name="data-forge-datasets",
    )
    with caplog.at_level("ERROR"):
        with pytest.raises(StorageServiceError) as exc_info:
            storage.upload_bytes_sync("datasets/ds_q/original/a.csv", b"a,b\n1,2\n", "text/csv")

    assert "invalid" in str(exc_info.value).lower()
    combined = str(exc_info.value) + " " + caplog.text
    assert "sensitive-endpoint" not in combined
    assert "super_secret_access_key_id" not in combined
    assert "super_secret_access_key_value" not in combined
    assert "endpoint_has_quotes=True" in caplog.text


def test_storage_service_logs_sanitized_client_error(caplog):
    class FailingS3Client(FakeS3Client):
        def put_object(self, Bucket, Key, Body, ContentType="application/octet-stream"):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "Denied secret_value"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
                "PutObject",
            )

    storage = StorageService(
        storage_mode="s3",
        endpoint_url="https://secret-endpoint.example",
        access_key_id="secret_key_id_123",
        secret_access_key="secret_value_456",
        region_name="us-east-2",
        bucket_name="data-forge-datasets",
        s3_client=FailingS3Client(),
    )
    with caplog.at_level("ERROR"):
        with pytest.raises(StorageServiceError):
            storage.upload_bytes_sync("datasets/ds_f/original/a.csv", b"a,b\n1,2\n", "text/csv")

    assert "code=AccessDenied" in caplog.text
    assert "http_status=403" in caplog.text
    assert "secret_key_id_123" not in caplog.text
    assert "secret_value_456" not in caplog.text
    assert "secret-endpoint.example" not in caplog.text
    assert "secret_value" not in caplog.text

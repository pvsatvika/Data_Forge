import io
import zipfile
from unittest.mock import AsyncMock, patch
import pandas as pd
import pytest

from app.db.models import DatasetModel, VersionModel, PlanModel, AnalysisModel, ValidationModel, ChangeLogModel, RollbackEventModel
from app.db.session import SessionLocal
from app.security.file_validation import neutralize_csv_cell, neutralize_csv_dataframe
from app.storage.service import storage_service


def _make_zip_bytes(entries: dict, compress_type=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress_type) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_xlsx_corrupt_archive_rejected(user_a_client):
    corrupt = b"PK\x03\x04this-is-corrupt-zip-data"
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("corrupt.xlsx", corrupt, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "corrupt" in res.json()["detail"].lower() or "malformed" in res.json()["detail"].lower()


def test_xlsx_missing_excel_structure_rejected(user_a_client):
    not_excel = _make_zip_bytes({"hello.txt": b"just a regular zip"})
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("fake_excel.xlsx", not_excel, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "required excel" in res.json()["detail"].lower()


def test_xlsx_zip_traversal_member_rejected(user_a_client):
    evil = _make_zip_bytes({
        "[Content_Types].xml": b"<Types/>",
        "xl/workbook.xml": b"<workbook/>",
        "../../evil.txt": b"escape",
    })
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("traversal.xlsx", evil, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "unsafe" in res.json()["detail"].lower()


def test_xlsx_too_many_entries_rejected(user_a_client):
    entries = {"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<workbook/>"}
    for i in range(505):
        entries[f"xl/worksheets/s{i}.xml"] = b"<s/>"
    too_many = _make_zip_bytes(entries)
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("many_entries.xlsx", too_many, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "too many entries" in res.json()["detail"].lower()


def test_xlsx_high_compression_ratio_zip_bomb_rejected(user_a_client):
    # Highly compressible 2 MB of zeros compresses to ~2 KB (ratio >> 100x)
    bomb = _make_zip_bytes({
        "[Content_Types].xml": b"<Types/>",
        "xl/workbook.xml": b"<workbook/>",
        "xl/worksheets/sheet1.xml": b"A" * (2 * 1024 * 1024),
    })
    res = user_a_client.post(
        "/api/v1/upload",
        files={"file": ("bomb.xlsx", bomb, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 400
    assert "compression ratio" in res.json()["detail"].lower()


def test_csv_formula_neutralization_headers_and_whitespace():
    assert neutralize_csv_cell("   =SUM(A1:A2)") == "'   =SUM(A1:A2)"
    assert neutralize_csv_cell("\t+1+1") == "'\t+1+1"
    assert neutralize_csv_cell("\n@cmd") == "'\n@cmd"
    assert neutralize_csv_cell("  -1+1") == "'  -1+1"
    assert neutralize_csv_cell(" -42.5 ") == " -42.5 "

    df = pd.DataFrame({"=BAD_HDR": [" =1+1", "safe"], "normal": ["ok", "ok"]})
    safe = neutralize_csv_dataframe(df)
    assert list(safe.columns) == ["'=BAD_HDR", "normal"]
    assert safe["'=BAD_HDR"].tolist() == ["' =1+1", "safe"]


def test_full_dataset_deletion_cascades_and_blocks_cross_user(user_a_client, user_b_client):
    up = user_a_client.post("/api/v1/upload", files={"file": ("del_test.csv", b"a,b\n1,2\n", "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    # Cross-user deletion must be blocked (404)
    assert user_b_client.delete(f"/api/v1/datasets/{ds_id}").status_code == 404

    # Simulate storage failure -> returns 503 and preserves DB metadata (retryable!)
    with patch.object(storage_service, "delete_dataset_namespace", new_callable=AsyncMock, return_value=False):
        fail_res = user_a_client.delete(f"/api/v1/datasets/{ds_id}")
        assert fail_res.status_code == 503

    # While status == "deleting", metadata GET remains readable (showing status)
    # and ALL processing/mutation/history routes return 409 so storage objects cannot be recreated.
    meta = user_a_client.get(f"/api/v1/datasets/{ds_id}")
    assert meta.status_code == 200
    assert meta.json()["status"] == "deleting"
    assert user_a_client.get(f"/api/v1/profile/{ds_id}").status_code == 409
    assert user_a_client.get(f"/api/v1/history/{ds_id}").status_code == 409
    assert user_a_client.post(f"/api/v1/execute/{ds_id}").status_code == 409
    assert user_a_client.post(f"/api/v1/rollback/{ds_id}", json={"target_version": 0}).status_code == 409
    assert user_a_client.post(f"/api/v1/history/{ds_id}/clear").status_code == 409
    assert user_a_client.get(f"/api/v1/download/{ds_id}").status_code == 409

    # Successful retry deletes storage + metadata atomically
    ok_res = user_a_client.delete(f"/api/v1/datasets/{ds_id}")
    assert ok_res.status_code == 200
    body = ok_res.json()
    assert body["dataset_id"] == ds_id
    assert body["storage_deleted"] is True
    assert body["deleted_records"] >= 1

    # Confirm metadata gone
    assert user_a_client.get(f"/api/v1/datasets/{ds_id}").status_code == 404
    db = SessionLocal()
    try:
        assert db.query(DatasetModel).filter(DatasetModel.id == ds_id).count() == 0
        assert db.query(VersionModel).filter(VersionModel.dataset_id == ds_id).count() == 0
        assert db.query(PlanModel).filter(PlanModel.dataset_id == ds_id).count() == 0
        assert db.query(AnalysisModel).filter(AnalysisModel.dataset_id == ds_id).count() == 0
        assert db.query(ValidationModel).filter(ValidationModel.dataset_id == ds_id).count() == 0
        assert db.query(ChangeLogModel).filter(ChangeLogModel.dataset_id == ds_id).count() == 0
        assert db.query(RollbackEventModel).filter(RollbackEventModel.dataset_id == ds_id).count() == 0
    finally:
        db.close()


def test_ensure_version_zero_aborts_and_cleans_s3_when_deletion_starts_mid_upload(user_a_client):
    """If DELETE marks status='deleting' while v0.parquet upload is in flight, abort and clean up S3 + DB."""
    from app.versioning import DatasetDeletingError, ensure_version_zero

    up = user_a_client.post("/api/v1/upload", files={"file": ("race_v0.csv", b"a,b\n1,2\n", "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    orig_upload = storage_service.upload_bytes_sync
    uploaded_keys = []
    deleted_keys = []
    orig_delete = storage_service.delete_object_sync

    def _racy_upload(object_path: str, data: bytes, content_type: str = "application/octet-stream"):
        stored = orig_upload(object_path=object_path, data=data, content_type=content_type)
        uploaded_keys.append(stored)
        # Simulate a concurrent DELETE committing status='deleting' on a separate DB session mid-upload
        other_db = SessionLocal()
        try:
            row = other_db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
            row.status = "deleting"
            other_db.commit()
        finally:
            other_db.close()
        return stored

    def _track_delete(object_path: str):
        deleted_keys.append(object_path)
        return orig_delete(object_path)

    db = SessionLocal()
    try:
        ds = db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
        df = pd.DataFrame({"a": [1], "b": [2]})
        with patch.object(storage_service, "upload_bytes_sync", side_effect=_racy_upload), \
             patch.object(storage_service, "delete_object_sync", side_effect=_track_delete):
            with pytest.raises(DatasetDeletingError):
                ensure_version_zero(db, ds, df)

        assert len(uploaded_keys) == 1
        assert uploaded_keys[0] in deleted_keys
        assert db.query(VersionModel).filter(VersionModel.dataset_id == ds_id).count() == 0
    finally:
        db.close()

    # Clean up dataset
    assert user_a_client.delete(f"/api/v1/datasets/{ds_id}").status_code == 200


def test_commit_new_version_aborts_and_cleans_s3_when_deletion_starts_mid_upload(user_a_client):
    """If DELETE marks status='deleting' while v1.parquet upload is in flight, abort, delete S3 object, and leave zero orphan rows."""
    from app.models.schemas import CellDiffRecord
    from app.versioning import DatasetDeletingError, commit_new_version

    up = user_a_client.post("/api/v1/upload", files={"file": ("race_v1.csv", b"a,b\n1,2\n", "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    orig_upload = storage_service.upload_bytes_sync
    orig_delete = storage_service.delete_object_sync
    uploaded_keys = []
    deleted_keys = []

    def _racy_upload(object_path: str, data: bytes, content_type: str = "application/octet-stream"):
        stored = orig_upload(object_path=object_path, data=data, content_type=content_type)
        uploaded_keys.append(stored)
        # Simulate a concurrent DELETE committing status='deleting' on a separate DB session mid-upload
        other_db = SessionLocal()
        try:
            row = other_db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
            row.status = "deleting"
            other_db.commit()
        finally:
            other_db.close()
        return stored

    def _track_delete(object_path: str):
        deleted_keys.append(object_path)
        return orig_delete(object_path)

    db = SessionLocal()
    try:
        ds = db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
        df_cleaned = pd.DataFrame({"a": [1], "b": [2]})
        diffs = [
            CellDiffRecord(
                row_index=0,
                column_name="a",
                old_value="1",
                new_value="1",
                operation="noop",
            )
        ]
        with patch.object(storage_service, "upload_bytes_sync", side_effect=_racy_upload), \
             patch.object(storage_service, "delete_object_sync", side_effect=_track_delete):
            with pytest.raises(DatasetDeletingError):
                commit_new_version(db, ds, df_cleaned, "plan_race_test", diffs)

        assert len(uploaded_keys) == 1
        assert uploaded_keys[0] in deleted_keys
        assert db.query(VersionModel).filter(VersionModel.dataset_id == ds_id).count() == 0
        assert db.query(ChangeLogModel).filter(ChangeLogModel.dataset_id == ds_id).count() == 0
        db.expire_all()
        live_ds = db.query(DatasetModel).filter(DatasetModel.id == ds_id).first()
        assert live_ds.current_version == 0
        assert live_ds.status == "deleting"
    finally:
        db.close()

    # Clean up dataset
    assert user_a_client.delete(f"/api/v1/datasets/{ds_id}").status_code == 200

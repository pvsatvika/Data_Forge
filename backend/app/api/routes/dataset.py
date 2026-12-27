import json
import logging
import uuid
import tempfile
import io
from pathlib import Path
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status, UploadFile, File, Query, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
import pandas as pd

from app.config.settings import settings
from app.storage.service import storage_service, StorageServiceError
from app.db.session import get_db

from app.db.models import (
    DatasetModel,
    AnalysisModel,
    PlanModel,
    VersionModel,
    ValidationModel,
    RollbackEventModel,
    ChangeLogModel
)
from app.models.schemas import (
    DatasetMetadata,
    DatasetProfile,
    SemanticAnalysisResponse,
    CleaningPlanResponse,
    CreatePlanRequest,
    PlanPreviewResponse,
    ExecutionResponse,
    ValidationReportResponse,
    DatasetHistoryResponse,
    VersionItem,
    RollbackRequest,
    RollbackResponse,
    ClearHistoryResponse,
    DeleteDatasetResponse
)
from app.security.auth import get_current_user, AuthenticatedUser
from app.security.quota import limiter, enforce_daily_quota, get_client_ip
from app.security.file_validation import (
    sanitize_filename,
    validate_uploaded_file_header,
    neutralize_csv_dataframe,
    calculate_sha256
)
from app.profiling.profiler import load_dataset_dataframe, profile_dataset_dataframe
from app.ai import SemanticAnalyzer, GroqClient, GroqClientError, ResponseValidationError
from app.planning import CleaningPlanBuilder
from app.loss_estimation import run_dry_run_simulation
from app.loss_estimation.simulator import apply_transformations_pipeline
from app.validation import run_validation_suite
from app.versioning import (
    DatasetDeletingError,
    ensure_version_zero,
    commit_new_version,
    perform_rollback,
    calculate_file_sha256
)

router = APIRouter(tags=["Datasets"])
logger = logging.getLogger(__name__)

def get_user_dataset_or_404(
    dataset_id: str,
    current_user_id: str,
    db: Session,
    *,
    allow_deleting: bool = False,
) -> DatasetModel:
    """
    Verify dataset existence and authenticated user ownership.
    Returns 404 if dataset does not exist, is unowned, or belongs to another user (hiding existence).
    Returns 409 Conflict on processing/mutation endpoints when dataset deletion is in progress.
    Automatic adoption of unowned datasets is strictly disabled in all environments.
    """
    db_dataset = db.query(DatasetModel).filter(DatasetModel.id == dataset_id).first()
    if not db_dataset or not db_dataset.owner_id or db_dataset.owner_id != current_user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset with ID '{dataset_id}' not found."
        )

    if not allow_deleting and db_dataset.status == "deleting":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dataset deletion is in progress. Processing and mutation operations are blocked; retry deletion to complete cleanup.",
        )

    return db_dataset

@router.post("/upload", response_model=DatasetMetadata, status_code=status.HTTP_201_CREATED)
@router.post("/datasets/upload", response_model=DatasetMetadata, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute")
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Ingest a CSV or XLSX dataset file for the authenticated user.
    Calculates SHA-256, stores original file immutably in private object storage, and attaches owner_id.
    """
    enforce_daily_quota(
        db,
        resource="upload",
        user_id=current_user.id,
        client_ip=get_client_ip(request),
        user_limit=settings.UPLOAD_USER_DAILY_LIMIT,
        ip_limit=settings.UPLOAD_IP_DAILY_LIMIT,
        global_limit=settings.UPLOAD_GLOBAL_DAILY_LIMIT,
    )

    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is missing from upload request."
        )

    clean_orig_filename = sanitize_filename(file.filename)
    
    try:
        content = await file.read()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to read uploaded file contents."
        )

    file_size = len(content)
    file_ext = validate_uploaded_file_header(clean_orig_filename, file_size, content=content)

    dataset_id = f"ds_{uuid.uuid4().hex[:12]}"
    object_path = storage_service.get_original_object_path(dataset_id, clean_orig_filename)

    content_type = "text/csv" if file_ext.lower() == ".csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    try:
        storage_path = await storage_service.upload_bytes(object_path, content, content_type=content_type)
    except StorageServiceError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e)
        )
    except Exception as exc:
        logger.error("Unexpected storage persistence error during upload: error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist dataset file in storage."
        )

    sha256_hash = calculate_sha256(content)

    db_dataset = DatasetModel(
        id=dataset_id,
        owner_id=current_user.id,
        original_filename=clean_orig_filename,
        file_type=file_ext,
        file_size=file_size,
        sha256=sha256_hash,
        storage_path=storage_path,
        upload_timestamp=datetime.utcnow(),
        status="uploaded",
        profile_status="pending",
        current_version=0
    )

    try:
        db.add(db_dataset)
        db.commit()
        db.refresh(db_dataset)
    except Exception as e:
        db.rollback()
        await storage_service.delete_object(storage_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to record dataset metadata in database."
        )

    return DatasetMetadata.model_validate(db_dataset)

@router.get("/datasets", response_model=List[DatasetMetadata])
async def list_datasets(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve uploaded datasets owned by the authenticated user."""
    datasets = (
        db.query(DatasetModel)
        .filter(DatasetModel.owner_id == current_user.id)
        .order_by(DatasetModel.upload_timestamp.desc())
        .all()
    )
    return [DatasetMetadata.model_validate(ds) for ds in datasets]

@router.get("/datasets/{dataset_id}", response_model=DatasetMetadata)
async def get_dataset(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Fetch dataset metadata by unique dataset ID for the authenticated owner."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db, allow_deleting=True)
    return DatasetMetadata.model_validate(db_dataset)

@router.get("/profile/{dataset_id}", response_model=DatasetProfile)
@router.get("/datasets/{dataset_id}/profile", response_model=DatasetProfile)
async def get_or_generate_profile(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve or generate statistical profile for an owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    if db_dataset.profile_status == "completed" and db_dataset.profile_json:
        try:
            profile_dict = json.loads(db_dataset.profile_json)
            return DatasetProfile.model_validate(profile_dict)
        except Exception:
            pass

    try:
        file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
    except StorageServiceError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset file is missing from server storage."
        )

    try:
        df = load_dataset_dataframe(file_bytes, db_dataset.file_type)
        profile = profile_dataset_dataframe(df, dataset_id)
    except Exception as e:
        db_dataset.profile_status = "failed"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Failed to profile dataset: {str(e)}"
        )

    profile_json_str = json.dumps(profile.model_dump())
    db_dataset.row_count = profile.row_count
    db_dataset.column_count = profile.column_count
    db_dataset.duplicate_row_count = profile.duplicate_row_count
    db_dataset.duplicate_row_percentage = profile.duplicate_row_percentage
    db_dataset.profile_status = "completed"
    db_dataset.status = "profiled"
    db_dataset.profile_json = profile_json_str

    db.commit()

    return profile

@router.post("/analyze/{dataset_id}", response_model=SemanticAnalysisResponse)
@router.post("/datasets/{dataset_id}/analyze", response_model=SemanticAnalysisResponse)
@limiter.limit("8/minute")
async def analyze_dataset_with_ai(
    request: Request,
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Trigger Groq AI semantic analysis on owned dataset profile."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    groq_client = GroqClient()
    if not groq_client.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Groq API key is not configured. Please set GROQ_API_KEY environment variable to enable AI semantic analysis."
        )

    enforce_daily_quota(
        db,
        resource="groq_analyze",
        user_id=current_user.id,
        client_ip=get_client_ip(request),
        user_limit=settings.GROQ_USER_DAILY_LIMIT,
        ip_limit=settings.GROQ_IP_DAILY_LIMIT,
        global_limit=settings.GROQ_GLOBAL_DAILY_LIMIT,
    )

    try:
        file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
    except StorageServiceError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dataset storage file not found."
        )

    try:
        df = load_dataset_dataframe(file_bytes, db_dataset.file_type)
        profile = profile_dataset_dataframe(df, dataset_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Failed to extract dataset profile for AI analysis."
        )


    analyzer = SemanticAnalyzer(client=groq_client)
    try:
        analysis_result = await analyzer.analyze_dataset_profile(profile)
    except GroqClientError as e:
        msg = str(e)
        if "rate limit" in msg.lower():
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="AI analysis rate limit reached. Please retry shortly.",
                headers={"Retry-After": "60"},
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Groq AI service error: {msg}"
        )
    except ResponseValidationError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"AI output validation failed: {str(e)}"
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal error during AI analysis."
        )

    db_analysis = AnalysisModel(
        id=analysis_result.analysis_id,
        dataset_id=dataset_id,
        model_used=analysis_result.model_used,
        analyzed_at=datetime.utcnow(),
        result_json=json.dumps(analysis_result.model_dump(mode="json"))
    )

    try:
        db.add(db_analysis)
        db.commit()
    except Exception:
        db.rollback()

    return analysis_result

@router.get("/analyze/{dataset_id}", response_model=SemanticAnalysisResponse)
@router.get("/datasets/{dataset_id}/analyze", response_model=SemanticAnalysisResponse)
async def get_latest_analysis(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve latest stored AI semantic analysis for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_analysis = (
        db.query(AnalysisModel)
        .filter(AnalysisModel.dataset_id == dataset_id)
        .order_by(AnalysisModel.analyzed_at.desc())
        .first()
    )

    if not db_analysis:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No AI semantic analysis found for dataset '{dataset_id}'. Trigger POST /api/v1/analyze/{dataset_id} first."
        )

    try:
        data = json.loads(db_analysis.result_json)
        return SemanticAnalysisResponse.model_validate(data)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to parse stored AI analysis record: {str(e)}"
        )

@router.post("/plan/{dataset_id}", response_model=CleaningPlanResponse, status_code=status.HTTP_201_CREATED)
@router.post("/datasets/{dataset_id}/plan", response_model=CleaningPlanResponse, status_code=status.HTTP_201_CREATED)
async def create_cleaning_plan(
    dataset_id: str,
    request_data: Optional[CreatePlanRequest] = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Construct a validated CleaningPlan from Groq AI analysis for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_analysis = (
        db.query(AnalysisModel)
        .filter(AnalysisModel.dataset_id == dataset_id)
        .order_by(AnalysisModel.analyzed_at.desc())
        .first()
    )

    if not db_analysis:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No AI semantic analysis found for dataset '{dataset_id}'. Run AI analysis first."
        )

    selected_items = request_data.selected_transformations if request_data else None

    if selected_items is not None and len(selected_items) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one transformation to continue."
        )

    column_types = {}
    if db_dataset.profile_json:
        try:
            profile_data = json.loads(db_dataset.profile_json)
            column_types = {col["column_name"]: col.get("inferred_type", "") for col in profile_data.get("columns", [])}
        except Exception:
            pass

    analysis_response = SemanticAnalysisResponse.model_validate(json.loads(db_analysis.result_json))
    plan_id = f"plan_{uuid.uuid4().hex[:12]}"

    try:
        plan_response = CleaningPlanBuilder.build_plan_from_analysis(
            analysis_response,
            plan_id,
            column_types=column_types,
            selected_transformations=selected_items
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc)
        )

    if len(plan_response.transformations) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one transformation to continue."
        )

    db_plan = PlanModel(
        id=plan_response.plan_id,
        dataset_id=dataset_id,
        analysis_id=analysis_response.analysis_id,
        status="draft",
        created_at=datetime.utcnow(),
        plan_json=json.dumps(plan_response.model_dump(mode="json"))
    )

    try:
        db.add(db_plan)
        db.commit()
        db.refresh(db_plan)
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to persist cleaning plan: {str(e)}"
        )

    return plan_response

@router.get("/plan/{dataset_id}", response_model=CleaningPlanResponse)
@router.get("/datasets/{dataset_id}/plan", response_model=CleaningPlanResponse)
async def get_latest_cleaning_plan(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve the latest cleaning plan for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_plan = (
        db.query(PlanModel)
        .filter(PlanModel.dataset_id == dataset_id)
        .order_by(PlanModel.created_at.desc())
        .first()
    )

    if not db_plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No cleaning plan found for dataset '{dataset_id}'."
        )

    return CleaningPlanResponse.model_validate(json.loads(db_plan.plan_json))

@router.post("/preview/{dataset_id}", response_model=PlanPreviewResponse)
@router.post("/datasets/{dataset_id}/preview", response_model=PlanPreviewResponse)
async def preview_cleaning_plan_dry_run(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Run in-memory dry-run simulation against an isolated copy of the owned dataset.
    Calculates cell diffs, transformation stats, and Information Loss Index.
    """
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_plan = (
        db.query(PlanModel)
        .filter(PlanModel.dataset_id == dataset_id)
        .order_by(PlanModel.created_at.desc())
        .first()
    )

    if not db_plan:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No cleaning plan found for dataset '{dataset_id}'. Create a cleaning plan first."
        )

    plan_obj = CleaningPlanResponse.model_validate(json.loads(db_plan.plan_json))
    try:
        file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
    except StorageServiceError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dataset storage file not found."
        )

    df_orig = load_dataset_dataframe(file_bytes, db_dataset.file_type)

    try:
        loss_summary, stats_list, cell_diffs, truncated = run_dry_run_simulation(
            df_original=df_orig,
            transformations=plan_obj.transformations
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Dry-run simulation rejected incompatible transformation: {exc}"
        )

    new_status = "awaiting_approval" if plan_obj.risk_summary.requires_approval else "simulated"
    plan_obj.status = new_status

    preview_response = PlanPreviewResponse(
        plan_id=plan_obj.plan_id,
        dataset_id=dataset_id,
        status=new_status,
        risk_summary=plan_obj.risk_summary,
        loss_summary=loss_summary,
        transformation_stats=stats_list,
        cell_diffs=cell_diffs,
        diff_truncated=truncated
    )

    db_plan.status = new_status
    db_plan.estimated_loss_score = loss_summary.estimated_loss_score
    db_plan.rows_affected = loss_summary.rows_affected
    db_plan.cells_changed = loss_summary.cells_changed
    db_plan.rows_removed = loss_summary.rows_removed
    db_plan.values_nullified = loss_summary.values_nullified
    db_plan.plan_json = json.dumps(plan_obj.model_dump(mode="json"))
    db_plan.preview_json = json.dumps(preview_response.model_dump(mode="json"))

    db.commit()

    return preview_response

@router.post("/plan/{plan_id}/approve", response_model=CleaningPlanResponse)
async def approve_cleaning_plan(
    plan_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Approval Gate Endpoint for owned dataset cleaning plan."""
    db_plan = db.query(PlanModel).filter(PlanModel.id == plan_id).first()
    if not db_plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cleaning plan with ID '{plan_id}' not found."
        )

    # Enforce dataset ownership check
    get_user_dataset_or_404(db_plan.dataset_id, current_user.id, db)

    if db_plan.status == "draft":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cleaning plan must be previewed/simulated before approval."
        )

    if db_plan.status == "executed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cleaning plan has already been executed."
        )

    plan_obj = CleaningPlanResponse.model_validate(json.loads(db_plan.plan_json))
    plan_obj.status = "approved"
    plan_obj.approved_at = datetime.utcnow()

    db_plan.status = "approved"
    db_plan.approved_at = plan_obj.approved_at
    db_plan.plan_json = json.dumps(plan_obj.model_dump(mode="json"))

    db.commit()

    return plan_obj

@router.post("/plan/{plan_id}/reject", response_model=CleaningPlanResponse)
async def reject_cleaning_plan(
    plan_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Reject a cleaning plan for owned dataset."""
    db_plan = db.query(PlanModel).filter(PlanModel.id == plan_id).first()
    if not db_plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cleaning plan with ID '{plan_id}' not found."
        )

    # Enforce dataset ownership check
    get_user_dataset_or_404(db_plan.dataset_id, current_user.id, db)

    plan_obj = CleaningPlanResponse.model_validate(json.loads(db_plan.plan_json))
    plan_obj.status = "rejected"

    db_plan.status = "rejected"
    db_plan.plan_json = json.dumps(plan_obj.model_dump(mode="json"))

    db.commit()

    return plan_obj

@router.post("/execute/{dataset_id}", response_model=ExecutionResponse)
@router.post("/datasets/{dataset_id}/execute", response_model=ExecutionResponse)
async def execute_approved_plan(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Execution Engine for owned dataset with approved plan."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_plan = (
        db.query(PlanModel)
        .filter(PlanModel.dataset_id == dataset_id)
        .order_by(PlanModel.created_at.desc())
        .first()
    )

    if not db_plan:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No cleaning plan found for dataset '{dataset_id}'."
        )

    plan_obj = CleaningPlanResponse.model_validate(json.loads(db_plan.plan_json))
    if plan_obj.status != "approved":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cleaning plan status is '{plan_obj.status}'. Only APPROVED plans can be executed."
        )

    if not db_plan.preview_json:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cleaning plan must complete a dry-run preview simulation before execution."
        )

    preview_obj = PlanPreviewResponse.model_validate(json.loads(db_plan.preview_json))

    try:
        file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
    except StorageServiceError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dataset storage file not found."
        )

    df_orig = load_dataset_dataframe(file_bytes, db_dataset.file_type)

    try:
        ensure_version_zero(db, db_dataset, df_orig)
    except DatasetDeletingError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Failed to create Version 0 Parquet snapshot: {str(e)}"
        )

    try:
        df_cleaned, _, _, cell_diffs, _ = apply_transformations_pipeline(df_orig, plan_obj.transformations)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Execution rejected incompatible transformation: {exc}"
        )

    profile = profile_dataset_dataframe(df_orig, dataset_id)
    overall_status, checks = run_validation_suite(df_orig, df_cleaned, profile, plan_obj, preview_obj)

    val_id = f"val_{uuid.uuid4().hex[:12]}"
    val_report = ValidationReportResponse(
        validation_id=val_id,
        dataset_id=dataset_id,
        plan_id=plan_obj.plan_id,
        overall_status=overall_status,
        created_at=datetime.utcnow(),
        checks=checks
    )

    db_val = ValidationModel(
        id=val_id,
        dataset_id=dataset_id,
        plan_id=plan_obj.plan_id,
        overall_status=overall_status,
        created_at=datetime.utcnow(),
        result_json=json.dumps(val_report.model_dump(mode="json"))
    )
    db.add(db_val)

    if overall_status == "FAIL":
        db_plan.status = "failed"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Transformation failed automated validation suite ({len([c for c in checks if c['status']=='FAIL'])} critical failures). Version commit aborted."
        )

    try:
        new_version = commit_new_version(
            db=db,
            dataset=db_dataset,
            df_cleaned=df_cleaned,
            plan_id=plan_obj.plan_id,
            cell_diffs=cell_diffs
        )
    except DatasetDeletingError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Failed to commit new version: {str(e)}"
        )

    plan_obj.status = "executed"
    db_plan.status = "executed"
    db_plan.executed_at = datetime.utcnow()
    db_plan.plan_json = json.dumps(plan_obj.model_dump(mode="json"))
    db_val.version_id = new_version.id

    db.commit()

    return ExecutionResponse(
        dataset_id=dataset_id,
        version_id=new_version.id,
        version_number=new_version.version_number,
        plan_id=plan_obj.plan_id,
        status="executed",
        sha256=new_version.sha256,
        row_count=new_version.row_count,
        column_count=new_version.column_count,
        validation_status=overall_status,
        executed_at=datetime.utcnow()
    )

@router.get("/validation/{dataset_id}", response_model=ValidationReportResponse)
@router.get("/datasets/{dataset_id}/validation", response_model=ValidationReportResponse)
async def get_latest_validation_report(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve latest automated validation report for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    db_val = (
        db.query(ValidationModel)
        .filter(ValidationModel.dataset_id == dataset_id)
        .order_by(ValidationModel.created_at.desc())
        .first()
    )

    if not db_val:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No validation reports found for dataset '{dataset_id}'."
        )

    return ValidationReportResponse.model_validate(json.loads(db_val.result_json))

@router.get("/history/{dataset_id}", response_model=DatasetHistoryResponse)
@router.get("/datasets/{dataset_id}/history", response_model=DatasetHistoryResponse)
async def get_dataset_version_history(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve complete immutable version history for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    try:
        file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
        df_orig = load_dataset_dataframe(file_bytes, db_dataset.file_type)
        ensure_version_zero(db, db_dataset, df_orig)
    except DatasetDeletingError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except Exception:
        pass

    db_versions = (
        db.query(VersionModel)
        .filter(VersionModel.dataset_id == dataset_id)
        .order_by(VersionModel.version_number.desc())
        .all()
    )

    version_items: List[VersionItem] = []
    for v in db_versions:
        version_items.append(
            VersionItem(
                version_id=v.id,
                dataset_id=v.dataset_id,
                version_number=v.version_number,
                parent_version_id=v.parent_version_id,
                sha256=v.sha256,
                row_count=v.row_count,
                column_count=v.column_count,
                created_at=v.created_at,
                pipeline_id=v.pipeline_id,
                status=v.status,
                is_active=(v.version_number == db_dataset.current_version)
            )
        )

    return DatasetHistoryResponse(
        dataset_id=dataset_id,
        current_version=db_dataset.current_version,
        versions=version_items
    )

@router.post("/rollback/{dataset_id}", response_model=RollbackResponse)
@router.post("/datasets/{dataset_id}/rollback", response_model=RollbackResponse)
async def rollback_dataset_version_endpoint(
    dataset_id: str,
    request: RollbackRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Rollback active dataset version for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    try:
        updated_dataset, target_ver = perform_rollback(
            db=db,
            dataset=db_dataset,
            target_version=request.target_version,
            reason=request.reason
        )
    except DatasetDeletingError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e)
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )

    return RollbackResponse(
        dataset_id=dataset_id,
        active_version=updated_dataset.current_version,
        message=f"Successfully rolled back dataset '{dataset_id}' active state to Version {request.target_version}.",
        sha256=target_ver.sha256,
        rolled_back_at=datetime.utcnow()
    )

@router.get("/download/{dataset_id}")
@router.get("/datasets/{dataset_id}/download")
@limiter.limit("30/minute")
async def download_dataset_version(
    request: Request,
    dataset_id: str,
    version: Optional[int] = Query(None, description="Target version number (defaults to active version)"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Download specified or active dataset version for owned dataset."""
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    enforce_daily_quota(
        db,
        resource="download",
        user_id=current_user.id,
        client_ip=get_client_ip(request),
        user_limit=settings.DOWNLOAD_USER_DAILY_LIMIT,
        ip_limit=settings.DOWNLOAD_IP_DAILY_LIMIT,
        global_limit=settings.DOWNLOAD_GLOBAL_DAILY_LIMIT,
    )

    target_ver_num = version if version is not None else db_dataset.current_version

    if target_ver_num == 0:
        try:
            file_bytes = await storage_service.download_bytes(db_dataset.storage_path)
        except StorageServiceError:
            raise HTTPException(status_code=404, detail="Original dataset file not found.")

        safe_dl_name = sanitize_filename(db_dataset.original_filename).replace('"', "").replace("'", "")
        media_type = "text/csv" if db_dataset.file_type.lower() == ".csv" else "application/octet-stream"
        return Response(
            content=file_bytes,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{safe_dl_name}"'}
        )
    else:
        ver_record = (
            db.query(VersionModel)
            .filter(VersionModel.dataset_id == dataset_id, VersionModel.version_number == target_ver_num)
            .first()
        )
        if not ver_record:
            raise HTTPException(status_code=404, detail=f"Version {target_ver_num} not found for dataset.")

        try:
            parquet_bytes = await storage_service.download_bytes(ver_record.file_path)
        except StorageServiceError:
            raise HTTPException(status_code=404, detail="Version file missing in storage.")

        df_ver = pd.read_parquet(io.BytesIO(parquet_bytes))
        df_export = neutralize_csv_dataframe(df_ver)
        csv_buffer = io.BytesIO()
        df_export.to_csv(csv_buffer, index=False)
        out_bytes = csv_buffer.getvalue()

        out_name = f"data_forge_{dataset_id}_v{target_ver_num}.csv"
        return Response(
            content=out_bytes,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{out_name}"'}
        )

@router.post("/history/{dataset_id}/clear", response_model=ClearHistoryResponse)
@router.post("/datasets/{dataset_id}/history/clear", response_model=ClearHistoryResponse)
@router.delete("/history/{dataset_id}", response_model=ClearHistoryResponse)
@router.delete("/datasets/{dataset_id}/history", response_model=ClearHistoryResponse)
async def clear_dataset_history(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Clear version history, change logs, and rollback events for an owned dataset.
    Preserves active version state & original baseline files while removing audit chain logs.
    Enforces authenticated user dataset ownership.
    """
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db)

    # 1. Delete change logs
    deleted_change_logs = (
        db.query(ChangeLogModel)
        .filter(ChangeLogModel.dataset_id == dataset_id)
        .delete(synchronize_session=False)
    )

    # 2. Delete rollback events
    deleted_rollback_events = (
        db.query(RollbackEventModel)
        .filter(RollbackEventModel.dataset_id == dataset_id)
        .delete(synchronize_session=False)
    )

    # 3. Delete non-active VersionModel records (preserve current active version and version 0)
    non_active_versions = (
        db.query(VersionModel)
        .filter(
            VersionModel.dataset_id == dataset_id,
            VersionModel.version_number != db_dataset.current_version,
            VersionModel.version_number != 0
        )
        .all()
    )

    deleted_versions_count = len(non_active_versions)
    for v in non_active_versions:
        try:
            if v.file_path != db_dataset.storage_path:
                await storage_service.delete_object(v.file_path)
        except Exception:
            pass
        db.delete(v)

    db.commit()

    total_cleared = deleted_change_logs + deleted_rollback_events + deleted_versions_count

    return ClearHistoryResponse(
        dataset_id=dataset_id,
        message=f"History records successfully cleared for dataset '{dataset_id}'.",
        cleared_records=total_cleared
    )


@router.delete("/datasets/{dataset_id}", response_model=DeleteDatasetResponse)
async def delete_dataset(
    dataset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Permanently delete an owned dataset, all associated metadata records
    (analyses, plans, versions, change logs, validations, rollback events),
    and all associated storage objects.

    Deletes storage objects BEFORE database metadata so failures remain safely
    retryable without leaving orphaned cloud storage files.
    """
    db_dataset = get_user_dataset_or_404(dataset_id, current_user.id, db, allow_deleting=True)

    # Collect all distinct storage object keys tied to this dataset
    versions = db.query(VersionModel).filter(VersionModel.dataset_id == dataset_id).all()
    object_paths = set()
    if db_dataset.storage_path:
        object_paths.add(db_dataset.storage_path)
    for v in versions:
        if v.file_path:
            object_paths.add(v.file_path)

    # Mark status="deleting" without holding a DB lock across network S3 calls,
    # keeping partial failures clearly visible and safely retryable.
    if db_dataset.status != "deleting":
        db_dataset.status = "deleting"
        db.commit()

    # 1. Remove all storage objects/namespace first (idempotent & retryable on failure)
    storage_ok = await storage_service.delete_dataset_namespace(dataset_id)
    if not storage_ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to delete dataset files from storage. Deletion is marked pending; please retry.",
        )

    for obj_path in object_paths:
        # Best-effort explicit deletion for any non-standard object keys
        if not obj_path.startswith(f"datasets/{dataset_id}/"):
            ok = await storage_service.delete_object(obj_path)
            if not ok:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Failed to delete an associated dataset file from storage. Please retry.",
                )

    # 2. Re-acquire dataset row lock on Postgres and delete all associated metadata atomically
    try:
        lock_q = (
            db.query(DatasetModel)
            .filter(DatasetModel.id == dataset_id, DatasetModel.owner_id == current_user.id)
            .populate_existing()
        )
        if db.bind is not None and db.bind.dialect.name != "sqlite":
            lock_q = lock_q.with_for_update()
        lock_q.first()

        deleted_count = 0
        deleted_count += db.query(ChangeLogModel).filter(ChangeLogModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(RollbackEventModel).filter(RollbackEventModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(ValidationModel).filter(ValidationModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(VersionModel).filter(VersionModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(PlanModel).filter(PlanModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(AnalysisModel).filter(AnalysisModel.dataset_id == dataset_id).delete(synchronize_session=False)
        deleted_count += db.query(DatasetModel).filter(DatasetModel.id == dataset_id, DatasetModel.owner_id == current_user.id).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Storage cleanup completed, but removing dataset metadata failed. Please retry deletion.",
        )

    return DeleteDatasetResponse(
        dataset_id=dataset_id,
        message=f"Dataset '{dataset_id}' and all associated records and files have been deleted.",
        deleted_records=deleted_count,
        storage_deleted=True,
    )



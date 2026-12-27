import json
from datetime import datetime
import pandas as pd
import pytest

from app.db.models import AnalysisModel, PlanModel
from app.db.session import SessionLocal
from app.loss_estimation.simulator import apply_transformations_pipeline, run_dry_run_simulation
from app.models.schemas import (
    CleaningPlanResponse,
    CleaningRecommendation,
    RiskSummary,
    SemanticAnalysisResponse,
    TransformationPlanItem,
)
from app.planning.builder import CleaningPlanBuilder
from app.transformations import validate_transformation_parameters
from app.transformations.operations import op_convert_type, op_fill_missing, op_replace_values


def test_reproduces_and_rejects_empty_string_fill_on_nullable_int64():
    """Exact production failure: convert_type('integer') -> Int64, then fill_missing(constant, '')."""
    df = pd.DataFrame({"quantity": ["2", "invalid", "5"]})
    df_int, _ = op_convert_type(df, "quantity", {"target_type": "integer"})
    assert str(df_int["quantity"].dtype) == "Int64"

    with pytest.raises(ValueError) as exc_info:
        op_fill_missing(df_int, "quantity", {"strategy": "constant", "value": ""})
    msg = str(exc_info.value)
    assert "quantity" in msg
    assert "integer" in msg.lower()
    # Original DataFrame must remain untouched
    assert df_int["quantity"].isna().sum() == 1


@pytest.mark.parametrize("bad_value", ["", "   ", "N/A", 1.5, True, None, float("nan"), float("inf")])
def test_fill_missing_rejects_incompatible_constants_on_int64(bad_value):
    df_int = pd.DataFrame({"qty": pd.Series([1, pd.NA, 3], dtype="Int64")})
    with pytest.raises(ValueError):
        op_fill_missing(df_int, "qty", {"strategy": "constant", "value": bad_value})


def test_fill_missing_accepts_valid_numeric_constants_on_int64():
    df_int = pd.DataFrame({"qty": pd.Series([1, pd.NA, 3], dtype="Int64")})

    out_int, stats = op_fill_missing(df_int, "qty", {"strategy": "constant", "value": 0})
    assert str(out_int["qty"].dtype) == "Int64"
    assert out_int["qty"].tolist() == [1, 0, 3]
    assert stats["changed_cells"] == 1

    out_float_int, _ = op_fill_missing(df_int, "qty", {"strategy": "constant", "value": 4.0})
    assert str(out_float_int["qty"].dtype) == "Int64"
    assert out_float_int["qty"].tolist() == [1, 4, 3]

    out_str_int, _ = op_fill_missing(df_int, "qty", {"strategy": "constant", "value": "7"})
    assert str(out_str_int["qty"].dtype) == "Int64"
    assert out_str_int["qty"].tolist() == [1, 7, 3]


def test_fill_missing_mean_median_mode_on_nullable_int64():
    # Exact integer mean/median keeps Int64
    df_exact = pd.DataFrame({"qty": pd.Series([2, pd.NA, 4], dtype="Int64")})
    out_exact, _ = op_fill_missing(df_exact, "qty", {"strategy": "mean"})
    assert str(out_exact["qty"].dtype) == "Int64"
    assert out_exact["qty"].tolist() == [2, 3, 4]

    # Fractional mean promotes cleanly to nullable Float64 (never strings, never truncates!)
    df_frac = pd.DataFrame({"qty": pd.Series([1, pd.NA, 2], dtype="Int64")})
    out_frac, _ = op_fill_missing(df_frac, "qty", {"strategy": "mean"})
    assert str(out_frac["qty"].dtype) == "Float64"
    assert out_frac["qty"].tolist() == [1.0, 1.5, 2.0]

    # Mode preserves Int64
    df_mode = pd.DataFrame({"qty": pd.Series([5, 5, pd.NA, 2], dtype="Int64")})
    out_mode, _ = op_fill_missing(df_mode, "qty", {"strategy": "mode"})
    assert str(out_mode["qty"].dtype) == "Int64"
    assert out_mode["qty"].tolist() == [5, 5, 5, 2]


def test_fill_missing_on_float_bool_datetime_and_text_columns():
    # Float64
    df_f = pd.DataFrame({"price": pd.Series([10.5, pd.NA, 20.0], dtype="Float64")})
    with pytest.raises(ValueError):
        op_fill_missing(df_f, "price", {"strategy": "constant", "value": "free"})
    out_f, _ = op_fill_missing(df_f, "price", {"strategy": "constant", "value": "15.25"})
    assert str(out_f["price"].dtype) == "Float64"
    assert out_f["price"].iloc[1] == 15.25

    # Nullable boolean
    df_b = pd.DataFrame({"paid": pd.Series([True, pd.NA, False], dtype="boolean")})
    with pytest.raises(ValueError):
        op_fill_missing(df_b, "paid", {"strategy": "constant", "value": "maybe"})
    out_b, _ = op_fill_missing(df_b, "paid", {"strategy": "constant", "value": "false"})
    assert bool(out_b["paid"].iloc[1]) is False

    # Datetime64
    df_d = pd.DataFrame({"order_date": pd.to_datetime(["2026-01-01", None, "2026-01-03"])})
    with pytest.raises(ValueError):
        op_fill_missing(df_d, "order_date", {"strategy": "constant", "value": "not-a-date"})
    out_d, _ = op_fill_missing(df_d, "order_date", {"strategy": "constant", "value": "2026-01-02"})
    assert out_d["order_date"].iloc[1] == pd.Timestamp("2026-01-02")

    # Text column fills both NaN and whitespace strings
    df_t = pd.DataFrame({"city": ["NYC", "   ", None]})
    out_t, stats_t = op_fill_missing(df_t, "city", {"strategy": "constant", "value": "Unknown"})
    assert out_t["city"].tolist() == ["NYC", "Unknown", "Unknown"]
    assert stats_t["changed_cells"] == 2


def test_registry_never_invents_empty_string_for_missing_constant_value():
    with pytest.raises(ValueError):
        validate_transformation_parameters("fill_missing", {"strategy": "constant"}, column_type="string")
    with pytest.raises(ValueError):
        validate_transformation_parameters("fill_missing", {"strategy": "constant"}, column_type="")
    with pytest.raises(ValueError):
        validate_transformation_parameters("fill_missing", {"strategy": "constant", "value": None}, column_type="integer")


def test_plan_builder_tracks_convert_type_before_fill_missing():
    """String column converted to integer in step 1 must reject empty-string constant fill in step 2."""
    analysis = SemanticAnalysisResponse(
        analysis_id="an_test",
        dataset_id="ds_test",
        model_used="openai/gpt-oss-120b",
        dataset_summary="Synthetic ecommerce orders",
        inferred_constraints=[],
        recommendations=[
            CleaningRecommendation(
                column="quantity",
                operation="convert_type",
                reason="Convert quantity to integer",
                confidence=0.9,
                risk="low",
                parameters={"target_type": "integer"},
            ),
            CleaningRecommendation(
                column="quantity",
                operation="fill_missing",
                reason="Fill missing quantity values",
                confidence=0.8,
                risk="medium",
                parameters={"strategy": "constant", "value": ""},
            ),
        ],
        warnings=[],
        analyzed_at=datetime.utcnow(),
    )

    # AI recommendation path skips incompatible recommendation without inventing '' or silently swapping to median
    plan_ai = CleaningPlanBuilder.build_plan_from_analysis(
        analysis,
        plan_id="plan_ai",
        column_types={"quantity": "string"},
    )
    assert len(plan_ai.transformations) == 1
    assert plan_ai.transformations[0].operation == "convert_type"

    # Explicit user selection path fails fast with an actionable ValueError
    with pytest.raises(ValueError) as exc_info:
        CleaningPlanBuilder.build_plan_from_analysis(
            analysis,
            plan_id="plan_user",
            column_types={"quantity": "string"},
            selected_transformations=[
                TransformationPlanItem(
                    column="quantity",
                    operation="convert_type",
                    reason="Convert quantity to integer",
                    confidence=0.9,
                    risk="low",
                    parameters={"target_type": "integer"},
                ),
                TransformationPlanItem(
                    column="quantity",
                    operation="fill_missing",
                    reason="Fill missing quantity",
                    confidence=0.8,
                    risk="medium",
                    parameters={"strategy": "constant", "value": ""},
                ),
            ],
        )
    assert "quantity" in str(exc_info.value)


def test_replace_values_on_nullable_int64_is_dtype_safe():
    df_int = pd.DataFrame({"qty": pd.Series([1, pd.NA, 999], dtype="Int64")})
    with pytest.raises(ValueError):
        op_replace_values(df_int, "qty", {"mapping": {"999": "bad"}})

    out, stats = op_replace_values(df_int, "qty", {"mapping": {"999": 0}})
    assert str(out["qty"].dtype) == "Int64"
    assert out["qty"].tolist() == [1, pd.NA, 0]
    assert stats["changed_cells"] == 1


def test_preview_and_execute_share_identical_pipeline_semantics():
    df_orig = pd.DataFrame(
        {
            "order_id": [1, 2, 3],
            "quantity": ["2", "bad", "4"],
            "email": [" Alice@Example.com ", "bob@example.com", "CAROL@EXAMPLE.COM"],
        }
    )
    steps = [
        TransformationPlanItem(
            column="quantity",
            operation="convert_type",
            reason="Cast quantity to integer",
            confidence=0.95,
            risk="low",
            parameters={"target_type": "integer"},
        ),
        TransformationPlanItem(
            column="quantity",
            operation="fill_missing",
            reason="Impute missing quantity with median",
            confidence=0.9,
            risk="medium",
            parameters={"strategy": "median"},
        ),
        TransformationPlanItem(
            column="email",
            operation="normalize_email",
            reason="Normalize customer email",
            confidence=0.95,
            risk="low",
            parameters={},
        ),
    ]

    sim_summary, sim_stats, sim_diffs, sim_trunc = run_dry_run_simulation(df_orig, steps)
    df_exec, exec_summary, exec_stats, exec_diffs, exec_trunc = apply_transformations_pipeline(df_orig, steps)

    assert sim_summary == exec_summary
    assert sim_stats == exec_stats
    assert sim_diffs == exec_diffs
    assert sim_trunc == exec_trunc
    assert str(df_exec["quantity"].dtype) == "Int64"
    assert df_exec["quantity"].tolist() == [2, 3, 4]
    assert df_exec["email"].tolist() == ["alice@example.com", "bob@example.com", "carol@example.com"]


def test_preview_endpoint_returns_422_instead_of_500_for_stored_incompatible_plan(user_a_client):
    csv_bytes = b"order_id,quantity\n1,2\n2,invalid\n3,5\n"
    up = user_a_client.post("/api/v1/upload", files={"file": ("ecommerce_orders.csv", csv_bytes, "text/csv")})
    assert up.status_code == 201
    ds_id = up.json()["id"]

    # Insert a stored legacy plan reproducing the exact Render production payload
    plan_obj = CleaningPlanResponse(
        plan_id="plan_legacy_int64",
        dataset_id=ds_id,
        analysis_id="an_legacy",
        status="draft",
        transformations=[
            TransformationPlanItem(
                column="quantity",
                operation="convert_type",
                reason="Convert quantity to integer",
                confidence=0.9,
                risk="low",
                parameters={"target_type": "integer"},
            ),
            TransformationPlanItem(
                column="quantity",
                operation="fill_missing",
                reason="Fill missing values",
                confidence=0.8,
                risk="medium",
                parameters={"strategy": "constant", "value": ""},
            ),
        ],
        risk_summary=RiskSummary(low_count=1, medium_count=1, high_count=0, requires_approval=True),
    )

    db = SessionLocal()
    try:
        db.add(
            AnalysisModel(
                id="an_legacy",
                dataset_id=ds_id,
                model_used="openai/gpt-oss-120b",
                analyzed_at=datetime.utcnow(),
                result_json="{}",
            )
        )
        db.add(
            PlanModel(
                id="plan_legacy_int64",
                dataset_id=ds_id,
                analysis_id="an_legacy",
                status="draft",
                created_at=datetime.utcnow(),
                plan_json=json.dumps(plan_obj.model_dump(mode="json")),
            )
        )
        db.commit()
    finally:
        db.close()

    res = user_a_client.post(f"/api/v1/preview/{ds_id}")
    assert res.status_code == 422
    detail = res.json()["detail"].lower()
    assert "quantity" in detail
    assert "integer" in detail or "empty string" in detail


def test_convert_type_boolean_strict_parsing_and_nullable_preservation():
    df = pd.DataFrame(
        {
            "flag": [
                "true", "FALSE", " Yes ", "no", "Y", "n", "T", "f", "ON", "off",
                "1", "0", 1, 0, 1.0, 0.0, True, False, None, "", "   ",
            ]
        }
    )
    out, stats = op_convert_type(df, "flag", {"target_type": "boolean"})
    assert str(out["flag"].dtype) == "boolean"
    expected = [
        True, False, True, False, True, False, True, False, True, False,
        True, False, True, False, True, False, True, False, pd.NA, pd.NA, pd.NA,
    ]
    for actual_v, exp_v in zip(out["flag"].tolist(), expected):
        if exp_v is pd.NA:
            assert pd.isna(actual_v)
        else:
            assert bool(actual_v) is exp_v
    assert stats["nulls_created"] == 2  # "" and "   " became NA


@pytest.mark.parametrize("ambiguous", [["maybe"], ["2"], [42], [1.5], [float("inf")], ["pending"]])
def test_convert_type_boolean_rejects_ambiguous_values(ambiguous):
    df = pd.DataFrame({"flag": ["true", ambiguous[0]]})
    with pytest.raises(ValueError) as exc_info:
        op_convert_type(df, "flag", {"target_type": "boolean"})
    assert "flag" in str(exc_info.value)
    assert "boolean" in str(exc_info.value).lower()


def test_large_integer_precision_preserved_and_fractional_promotion_guarded():
    big_val = 9007199254740993  # 2**53 + 1 (not exactly representable in float64)
    df = pd.DataFrame({"order_ref": [str(big_val), str(big_val + 1), None]})
    out_int, _ = op_convert_type(df, "order_ref", {"target_type": "integer"})
    assert str(out_int["order_ref"].dtype) == "Int64"
    assert int(out_int["order_ref"].iloc[0]) == big_val
    assert int(out_int["order_ref"].iloc[1]) == big_val + 1
    assert pd.isna(out_int["order_ref"].iloc[2])

    # Mean of (big_val, big_val+1) is fractional -> must reject instead of silently rounding
    with pytest.raises(ValueError) as exc_info:
        op_fill_missing(out_int, "order_ref", {"strategy": "mean"})
    assert "2^53" in str(exc_info.value) or "precision" in str(exc_info.value).lower()


def test_non_finite_values_in_numeric_ops():
    df = pd.DataFrame({"amount": [10.0, float("inf"), float("-inf"), None, 20.0]})
    out_mean, _ = op_fill_missing(df, "amount", {"strategy": "mean"})
    assert out_mean["amount"].iloc[3] == 15.0

    out_int, _ = op_convert_type(df, "amount", {"target_type": "integer"})
    assert str(out_int["amount"].dtype) == "Int64"
    assert pd.isna(out_int["amount"].iloc[1])
    assert pd.isna(out_int["amount"].iloc[2])
    assert int(out_int["amount"].iloc[0]) == 10
    assert int(out_int["amount"].iloc[4]) == 20


def test_all_transformations_handle_empty_dataframe_and_all_null_columns():
    from app.transformations.operations import (
        op_trim_whitespace,
        op_lowercase,
        op_uppercase,
        op_normalize_email,
        op_normalize_phone,
        op_normalize_dates,
        op_remove_duplicates,
    )

    empty_df = pd.DataFrame({"s": pd.Series([], dtype="object"), "n": pd.Series([], dtype="Int64")})
    for fn, col, params in [
        (op_trim_whitespace, "s", {}),
        (op_lowercase, "s", {}),
        (op_uppercase, "s", {}),
        (op_normalize_email, "s", {}),
        (op_normalize_phone, "s", {}),
        (op_normalize_dates, "s", {}),
        (op_fill_missing, "n", {"strategy": "constant", "value": 0}),
        (op_replace_values, "s", {"mapping": {"a": "b"}}),
        (op_convert_type, "n", {"target_type": "integer"}),
        (op_remove_duplicates, "s", {}),
    ]:
        out, _ = fn(empty_df, col, params)
        assert len(out) == 0

    all_null_df = pd.DataFrame({"s": pd.Series([None, None], dtype="object"), "n": pd.Series([pd.NA, pd.NA], dtype="Int64")})
    for fn, col in [
        (op_trim_whitespace, "s"),
        (op_lowercase, "s"),
        (op_uppercase, "s"),
        (op_normalize_email, "s"),
        (op_normalize_phone, "s"),
        (op_normalize_dates, "s"),
    ]:
        out, stats = fn(all_null_df, col, {})
        assert stats["changed_cells"] == 0

    with pytest.raises(ValueError):
        op_fill_missing(all_null_df, "n", {"strategy": "mean"})
    with pytest.raises(ValueError):
        op_fill_missing(all_null_df, "n", {"strategy": "mode"})


def test_categorical_and_text_guardrails_and_string_null_preservation():
    from app.transformations.operations import op_trim_whitespace, op_normalize_dates

    df_cat = pd.DataFrame({"tier": pd.Categorical(["  Gold ", "Silver", None])})
    out_cat, stats_cat = op_trim_whitespace(df_cat, "tier", {})
    assert stats_cat["changed_cells"] == 1
    assert out_cat["tier"].iloc[0] == "Gold"
    assert pd.isna(out_cat["tier"].iloc[2])

    df_int = pd.DataFrame({"qty": pd.Series([1, pd.NA, 3], dtype="Int64")})
    with pytest.raises(ValueError):
        op_trim_whitespace(df_int, "qty", {})
    with pytest.raises(ValueError):
        op_normalize_dates(df_int, "qty", {})

    # convert_type -> string must preserve real nulls instead of literal '<NA>'
    out_str, _ = op_convert_type(df_int, "qty", {"target_type": "string"})
    assert str(out_str["qty"].dtype) == "string"
    assert pd.isna(out_str["qty"].iloc[1])


def test_plan_builder_surfaces_skipped_ai_recommendations_in_warnings():
    analysis = SemanticAnalysisResponse(
        analysis_id="an_warn",
        dataset_id="ds_warn",
        model_used="openai/gpt-oss-120b",
        dataset_summary="Test",
        inferred_constraints=[],
        recommendations=[
            CleaningRecommendation(
                column="quantity",
                operation="convert_type",
                reason="Convert to integer",
                confidence=0.9,
                risk="low",
                parameters={"target_type": "integer"},
            ),
            CleaningRecommendation(
                column="quantity",
                operation="fill_missing",
                reason="Fill missing",
                confidence=0.8,
                risk="medium",
                parameters={"strategy": "constant", "value": ""},
            ),
        ],
        warnings=[],
        analyzed_at=datetime.utcnow(),
    )
    plan = CleaningPlanBuilder.build_plan_from_analysis(analysis, "plan_warn", column_types={"quantity": "string"})
    assert len(plan.transformations) == 1
    assert len(plan.warnings) == 1
    assert "fill_missing" in plan.warnings[0]
    assert "quantity" in plan.warnings[0]


def test_unhandled_exception_handler_returns_sanitized_json_with_trusted_cors():
    from fastapi.testclient import TestClient
    from app.main import app

    route_path = "/api/v1/__test_boom__"
    if not any(getattr(r, "path", None) == route_path for r in app.routes):
        @app.get(route_path)
        def _boom():
            raise RuntimeError("secret_db_password_leak")

    tc = TestClient(app, raise_server_exceptions=False)
    trusted = tc.get(route_path, headers={"Origin": "https://data-forge-phi-six.vercel.app"})
    assert trusted.status_code == 500
    assert trusted.json() == {"detail": "An unexpected internal server error occurred."}
    assert "secret_db_password_leak" not in trusted.text
    assert trusted.headers.get("access-control-allow-origin") == "https://data-forge-phi-six.vercel.app"
    assert trusted.headers.get("access-control-allow-credentials") == "true"

    untrusted = tc.get(route_path, headers={"Origin": "https://evil.example"})
    assert untrusted.status_code == 500
    assert untrusted.headers.get("access-control-allow-origin") is None

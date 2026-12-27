from typing import List, Dict, Optional
from app.models.schemas import (
    SemanticAnalysisResponse,
    TransformationPlanItem,
    RiskSummary,
    CleaningPlanResponse
)
from app.transformations import get_transformation_function, validate_transformation_parameters

class CleaningPlanBuilder:
    @staticmethod
    def build_plan_from_analysis(
        analysis: SemanticAnalysisResponse,
        plan_id: str,
        column_types: Optional[Dict[str, str]] = None,
        selected_transformations: Optional[List[TransformationPlanItem]] = None
    ) -> CleaningPlanResponse:
        """
        Convert AI analysis recommendations or explicitly user-selected transformations into a validated CleaningPlan.
        Validates every operation against the deterministic registry allow-list and parameters.
        Enforces type compatibility for numeric/categorical columns and calculates RiskSummary.
        """
        validated_items: List[TransformationPlanItem] = []
        plan_warnings: List[str] = []
        effective_col_types: Dict[str, str] = dict(column_types or {})
        user_selected = selected_transformations is not None
        low_cnt = 0
        med_cnt = 0
        high_cnt = 0

        if user_selected:
            items_to_process = selected_transformations
        else:
            items_to_process = [
                TransformationPlanItem(
                    column=rec.column,
                    operation=rec.operation,
                    reason=rec.reason,
                    confidence=rec.confidence,
                    risk=rec.risk,
                    parameters=rec.parameters
                )
                for rec in analysis.recommendations
            ]

        for rec in items_to_process:
            op_name = rec.operation.strip().lower()
            col_type = effective_col_types.get(rec.column, "")
            try:
                # Enforce transformation registry validation against the EFFECTIVE column type
                # (accounts for earlier convert_type steps in the same plan)
                get_transformation_function(op_name)
                validated_params = validate_transformation_parameters(
                    op_name,
                    rec.parameters,
                    rec.reason,
                    column_type=col_type,
                    column_name=rec.column,
                )
            except ValueError as exc:
                if user_selected:
                    # Surface actionable error for explicit user selections instead of silently
                    # mutating or dropping incompatible parameters
                    raise ValueError(f"Invalid transformation '{op_name}' on column '{rec.column}': {exc}")
                # For raw LLM recommendations, skip incompatible items and surface clearly in warnings
                plan_warnings.append(
                    f"Skipped AI recommendation '{op_name}' on column '{rec.column}': {exc}"
                )
                continue

            # Track sequential dtype changes so downstream steps validate against the live dtype
            if op_name == "convert_type" and rec.column:
                effective_col_types[rec.column] = str(validated_params.get("target_type", col_type))

            item = TransformationPlanItem(
                column=rec.column,
                operation=op_name,
                reason=rec.reason,
                confidence=rec.confidence,
                risk=rec.risk,
                parameters=validated_params
            )
            validated_items.append(item)

            if rec.risk == "low":
                low_cnt += 1
            elif rec.risk == "medium":
                med_cnt += 1
            elif rec.risk == "high":
                high_cnt += 1

        requires_approval = med_cnt > 0 or high_cnt > 0 or any(i.operation == "remove_duplicates" for i in validated_items)

        risk_summary = RiskSummary(
            low_count=low_cnt,
            medium_count=med_cnt,
            high_count=high_cnt,
            requires_approval=requires_approval
        )

        return CleaningPlanResponse(
            plan_id=plan_id,
            dataset_id=analysis.dataset_id,
            analysis_id=analysis.analysis_id,
            status="draft",
            transformations=validated_items,
            risk_summary=risk_summary,
            warnings=plan_warnings,
        )

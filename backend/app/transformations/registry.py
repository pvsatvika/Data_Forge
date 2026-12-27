import math
from typing import Dict, Callable, Tuple, Any
import pandas as pd

from app.transformations.operations import (
    op_trim_whitespace,
    op_lowercase,
    op_uppercase,
    op_normalize_email,
    op_normalize_phone,
    op_fill_missing,
    op_replace_values,
    op_convert_type,
    op_normalize_dates,
    op_remove_duplicates,
)

TransformationFunc = Callable[[pd.DataFrame, str, Dict[str, Any]], Tuple[pd.DataFrame, Dict[str, int]]]

TRANSFORMATION_REGISTRY: Dict[str, TransformationFunc] = {
    "trim_whitespace": op_trim_whitespace,
    "lowercase": op_lowercase,
    "uppercase": op_uppercase,
    "normalize_email": op_normalize_email,
    "normalize_phone": op_normalize_phone,
    "fill_missing": op_fill_missing,
    "replace_values": op_replace_values,
    "convert_type": op_convert_type,
    "normalize_dates": op_normalize_dates,
    "remove_duplicates": op_remove_duplicates,
}

ALLOW_LISTED_OPERATIONS = list(TRANSFORMATION_REGISTRY.keys())

_INT_TYPE_NAMES = {"int", "integer", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64"}
_FLOAT_TYPE_NAMES = {"float", "float16", "float32", "float64", "double", "numeric", "number", "decimal"}
_BOOL_TYPE_NAMES = {"bool", "boolean"}
_DATE_TYPE_NAMES = {"date", "datetime", "timestamp", "datetime64"}


def infer_logical_type_from_dtype(series: pd.Series) -> str:
    """Map a live Pandas Series dtype to the canonical logical type name used by validators."""
    if pd.api.types.is_bool_dtype(series.dtype):
        return "boolean"
    if pd.api.types.is_integer_dtype(series.dtype):
        return "integer"
    if pd.api.types.is_float_dtype(series.dtype):
        return "float"
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return "date"
    return "string"


def get_transformation_function(operation: str) -> TransformationFunc:
    """
    Lookup transformation function from strict allow-list registry.
    Raises ValueError if operation is not allowed.
    """
    op = operation.strip().lower()
    if op not in TRANSFORMATION_REGISTRY:
        raise ValueError(f"Operation '{operation}' is not in the deterministic allow-list registry.")
    return TRANSFORMATION_REGISTRY[op]


def coerce_constant_for_type(value: Any, column_type: str, column_name: str = "") -> Any:
    """
    Strictly validate and coerce a constant fill value for a target logical column type.
    Never silently invents empty strings or converts numeric columns into strings.
    """
    col_label = f"column '{column_name}'" if column_name else "column"
    norm_type = (column_type or "").strip().lower()

    if value is None:
        raise ValueError(
            f"A non-null constant 'value' is required for fill_missing on {col_label} "
            f"(use strategy 'mean', 'median', or 'mode' to impute automatically)."
        )

    if norm_type in _INT_TYPE_NAMES:
        if isinstance(value, bool):
            raise ValueError(
                f"Cannot fill integer {col_label} with boolean value {value!r}. "
                f"Provide a valid integer constant or use strategy 'median', 'mean', or 'mode'."
            )
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError(
                    f"Cannot fill integer {col_label} with non-integer value {value!r}. "
                    f"Provide a whole integer constant or use strategy 'median', 'mean', or 'mode'."
                )
            return int(value)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError(
                    f"Cannot fill integer {col_label} with empty string ''. "
                    f"Provide a valid integer constant or use strategy 'median', 'mean', or 'mode'."
                )
            try:
                num = float(stripped)
            except ValueError:
                raise ValueError(
                    f"Cannot fill integer {col_label} with non-numeric value {value!r}. "
                    f"Provide a valid integer constant or use strategy 'median', 'mean', or 'mode'."
                )
            if not math.isfinite(num) or not num.is_integer():
                raise ValueError(
                    f"Cannot fill integer {col_label} with non-integer value {value!r}. "
                    f"Provide a whole integer constant or use strategy 'median', 'mean', or 'mode'."
                )
            return int(num)
        raise ValueError(
            f"Cannot fill integer {col_label} with incompatible value {value!r}."
        )

    if norm_type in _FLOAT_TYPE_NAMES:
        if isinstance(value, bool):
            raise ValueError(
                f"Cannot fill numeric {col_label} with boolean value {value!r}. "
                f"Provide a valid numeric constant or use strategy 'median', 'mean', or 'mode'."
            )
        if isinstance(value, (int, float)):
            num = float(value)
            if not math.isfinite(num):
                raise ValueError(
                    f"Cannot fill numeric {col_label} with non-finite value {value!r}."
                )
            return num
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError(
                    f"Cannot fill numeric {col_label} with empty string ''. "
                    f"Provide a valid numeric constant or use strategy 'median', 'mean', or 'mode'."
                )
            try:
                num = float(stripped)
            except ValueError:
                raise ValueError(
                    f"Cannot fill numeric {col_label} with non-numeric value {value!r}. "
                    f"Provide a valid numeric constant or use strategy 'median', 'mean', or 'mode'."
                )
            if not math.isfinite(num):
                raise ValueError(
                    f"Cannot fill numeric {col_label} with non-finite value {value!r}."
                )
            return num
        raise ValueError(
            f"Cannot fill numeric {col_label} with incompatible value {value!r}."
        )

    if norm_type in _BOOL_TYPE_NAMES:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            low = value.strip().lower()
            if low == "true":
                return True
            if low == "false":
                return False
        raise ValueError(
            f"Cannot fill boolean {col_label} with incompatible value {value!r}. "
            f"Provide true/false or use strategy 'mode'."
        )

    if norm_type in _DATE_TYPE_NAMES:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"Cannot fill date {col_label} with empty or non-string value {value!r}. "
                f"Provide a valid ISO date string (YYYY-MM-DD) or use strategy 'mode'."
            )
        try:
            parsed = pd.to_datetime(value.strip(), errors="raise")
        except Exception:
            raise ValueError(
                f"Cannot fill date {col_label} with invalid date value {value!r}. "
                f"Provide a valid ISO date string (YYYY-MM-DD) or use strategy 'mode'."
            )
        return parsed.strftime("%Y-%m-%d")

    # String / categorical / unspecified types: preserve explicit string/scalar value as-is
    return value


def validate_transformation_parameters(
    operation: str,
    parameters: Dict[str, Any],
    reason: str = "",
    column_type: str = "",
    column_name: str = "",
) -> Dict[str, Any]:
    """
    Strict server-side validation for operation parameters.
    Rejects malicious, missing, or dtype-incompatible parameters with actionable ValueErrors.
    Never silently invents empty-string fill values.
    """
    op = operation.strip().lower()
    params = dict(parameters or {})
    reason_lower = (reason or "").lower()
    col_type_lower = (column_type or "").lower().strip()
    is_numeric_col = col_type_lower in _INT_TYPE_NAMES or col_type_lower in _FLOAT_TYPE_NAMES

    if op == "fill_missing":
        raw_strategy = params.get("strategy")
        if raw_strategy is not None and str(raw_strategy).strip() != "":
            strategy = str(raw_strategy).strip().lower()
            if strategy not in ("constant", "mean", "median", "mode"):
                raise ValueError(
                    f"Invalid strategy '{strategy}' for fill_missing. Allowed: constant, mean, median, mode."
                )
        else:
            if "mean" in reason_lower:
                strategy = "mean"
            elif "median" in reason_lower:
                strategy = "median"
            elif "mode" in reason_lower:
                strategy = "mode"
            else:
                strategy = "median" if is_numeric_col else "constant"

        if strategy == "constant":
            if "value" not in params or params.get("value") is None:
                col_label = f"column '{column_name}'" if column_name else "column"
                raise ValueError(
                    f"Parameter 'value' is required for fill_missing strategy 'constant' on {col_label}. "
                    f"Provide a dtype-compatible value or choose strategy 'mean', 'median', or 'mode'."
                )
            coerced_value = coerce_constant_for_type(params.get("value"), col_type_lower, column_name=column_name)
            return {"strategy": strategy, "value": coerced_value}

        if strategy in ("mean", "median") and col_type_lower and not is_numeric_col:
            # Allow string columns that contain numeric text to still be evaluated at runtime
            # only if their logical type is string/object; block strictly for bool/date.
            if col_type_lower in _BOOL_TYPE_NAMES or col_type_lower in _DATE_TYPE_NAMES:
                col_label = f"column '{column_name}'" if column_name else "column"
                raise ValueError(
                    f"Strategy '{strategy}' is not supported for {col_type_lower} {col_label}. "
                    f"Use strategy 'mode' or 'constant'."
                )

        return {"strategy": strategy, "value": None}

    elif op == "replace_values":
        mapping = params.get("mapping")
        if not isinstance(mapping, dict) or not mapping:
            raise ValueError("Parameter 'mapping' must be a non-empty dictionary for replace_values.")
        return {"mapping": mapping}

    elif op == "convert_type":
        raw_type = params.get("target_type")
        if raw_type is not None and str(raw_type).strip() != "":
            target_type = str(raw_type).strip().lower()
            if target_type not in ("string", "integer", "float", "boolean", "date"):
                raise ValueError(
                    f"Invalid target_type '{target_type}' for convert_type. "
                    f"Allowed: string, integer, float, boolean, date."
                )
        else:
            if "int" in reason_lower or "integer" in reason_lower:
                target_type = "integer"
            elif "float" in reason_lower or "decimal" in reason_lower or "numeric" in reason_lower:
                target_type = "float"
            elif "bool" in reason_lower:
                target_type = "boolean"
            elif "date" in reason_lower:
                target_type = "date"
            else:
                target_type = "string"
        return {"target_type": target_type}

    return params

import math
import re
from typing import Tuple, Dict, Any, List
import pandas as pd
import numpy as np

_MAX_EXACT_FLOAT_INT = 2 ** 53
_TRUE_BOOL_TOKENS = {"true", "1", "yes", "y", "t", "on"}
_FALSE_BOOL_TOKENS = {"false", "0", "no", "n", "f", "off"}


def _is_text_like_series(s: pd.Series) -> bool:
    return (
        pd.api.types.is_string_dtype(s.dtype)
        or pd.api.types.is_object_dtype(s.dtype)
        or isinstance(s.dtype, pd.CategoricalDtype)
    )


def _assert_text_compatible(s: pd.Series, column: str, operation: str) -> None:
    if not _is_text_like_series(s):
        raise ValueError(
            f"Operation '{operation}' requires a text/categorical column, "
            f"but column '{column}' has dtype '{s.dtype}'."
        )


def _apply_text_transform(
    df: pd.DataFrame,
    column: str,
    operation: str,
    transform_fn,
) -> Tuple[pd.DataFrame, Dict[str, int]]:
    df_out = df.copy()
    if column not in df_out.columns:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    s = df_out[column]
    _assert_text_compatible(s, column, operation)

    non_nulls = s.dropna()
    if len(non_nulls) == 0:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    str_vals = non_nulls.astype(str)
    transformed = transform_fn(str_vals)

    changed_mask = str_vals != transformed
    changed_cells = int(changed_mask.sum())

    if isinstance(s.dtype, pd.CategoricalDtype):
        df_out[column] = s.astype("object")
    df_out.loc[non_nulls.index, column] = transformed
    return df_out, {"affected_rows": changed_cells, "changed_cells": changed_cells, "nulls_created": 0, "rows_removed": 0}


def op_trim_whitespace(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Trim leading/trailing whitespace from a string/categorical column."""
    return _apply_text_transform(df, column, "trim_whitespace", lambda s: s.str.strip())


def op_lowercase(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Convert string/categorical column values to lowercase."""
    return _apply_text_transform(df, column, "lowercase", lambda s: s.str.lower())


def op_uppercase(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Convert string/categorical column values to uppercase."""
    return _apply_text_transform(df, column, "uppercase", lambda s: s.str.upper())


def op_normalize_email(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Normalize email addresses by stripping whitespace and lowercasing."""
    return _apply_text_transform(df, column, "normalize_email", lambda s: s.str.strip().str.lower())


def op_normalize_phone(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Clean phone numbers by removing unusual spaces/dashes and standardizing format."""
    def clean_phone(p: str) -> str:
        digits = re.sub(r"\D", "", p)
        if len(digits) == 10:
            return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
        elif len(digits) == 11 and digits.startswith("1"):
            return f"+1 ({digits[1:4]}) {digits[4:7]}-{digits[7:]}"
        elif len(digits) > 0:
            return digits
        return p.strip()

    return _apply_text_transform(df, column, "normalize_phone", lambda s: s.apply(clean_phone))

def op_fill_missing(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """
    Fill missing (null) values in column using strict dtype-aware semantics.
    Supported strategies: 'constant', 'mean', 'median', 'mode'.
    Never silently converts numeric columns to strings or injects empty strings into numeric dtypes.
    """
    from app.transformations.registry import coerce_constant_for_type, infer_logical_type_from_dtype

    df_out = df.copy()
    if column not in df_out.columns:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    strategy = str(parameters.get("strategy", "constant")).strip().lower()
    value = parameters.get("value")
    s = df_out[column]
    is_text_col = _is_text_like_series(s)
    is_int_col = pd.api.types.is_integer_dtype(s.dtype)
    is_datetime_col = pd.api.types.is_datetime64_any_dtype(s.dtype)
    logical_type = infer_logical_type_from_dtype(s)

    if is_text_col:
        null_mask = (s.isna() | (s.notna() & s.astype(str).str.strip().eq(""))).fillna(False).astype(bool)
    else:
        null_mask = s.isna().fillna(False).astype(bool)

    null_count = int(null_mask.sum())
    if null_count == 0:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    fill_val: Any = None
    if strategy == "constant":
        if value is None:
            raise ValueError(
                f"Parameter 'value' is required for fill_missing strategy 'constant' on column '{column}' "
                f"(dtype '{s.dtype}'). Provide a valid value or use strategy 'median', 'mean', or 'mode'."
            )
        fill_val = coerce_constant_for_type(value, logical_type, column_name=column)
        if is_datetime_col:
            fill_val = pd.Timestamp(fill_val)
    elif strategy in ("mean", "median"):
        if is_int_col:
            non_null_ints = [int(v) for v in s.dropna().tolist()]
            if len(non_null_ints) == 0:
                raise ValueError(f"Cannot compute {strategy} for non-numeric or empty/non-finite column '{column}'.")
            if any(abs(v) > _MAX_EXACT_FLOAT_INT for v in non_null_ints):
                if strategy == "mean":
                    total = sum(non_null_ints)
                    if total % len(non_null_ints) != 0:
                        raise ValueError(
                            f"Cannot promote integer column '{column}' to Float64 for fractional {strategy} "
                            f"without losing precision on integers larger than 2^53. "
                            f"Use strategy 'mode' or an exact integer constant instead."
                        )
                    fill_val = total // len(non_null_ints)
                else:
                    ordered = sorted(non_null_ints)
                    mid = len(ordered) // 2
                    if len(ordered) % 2 == 1:
                        fill_val = ordered[mid]
                    elif (ordered[mid - 1] + ordered[mid]) % 2 == 0:
                        fill_val = (ordered[mid - 1] + ordered[mid]) // 2
                    else:
                        raise ValueError(
                            f"Cannot promote integer column '{column}' to Float64 for fractional {strategy} "
                            f"without losing precision on integers larger than 2^53. "
                            f"Use strategy 'mode' or an exact integer constant instead."
                        )
            else:
                num_s = pd.to_numeric(s, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
                computed = round(float(num_s.mean() if strategy == "mean" else num_s.median()), 4)
                if not math.isfinite(computed):
                    raise ValueError(f"Cannot compute finite {strategy} for column '{column}'.")
                if computed.is_integer():
                    fill_val = int(computed)
                else:
                    df_out[column] = s.astype("Float64")
                    fill_val = computed
        else:
            num_s = pd.to_numeric(s, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
            if len(num_s) == 0:
                raise ValueError(f"Cannot compute {strategy} for non-numeric or empty/non-finite column '{column}'.")
            computed = round(float(num_s.mean() if strategy == "mean" else num_s.median()), 4)
            if not math.isfinite(computed):
                raise ValueError(f"Cannot compute finite {strategy} for column '{column}'.")
            fill_val = computed
    elif strategy == "mode":
        candidates = s.loc[~null_mask].dropna()
        mode_s = candidates.mode()
        if len(mode_s) == 0:
            raise ValueError(f"Cannot compute mode for column '{column}' (no non-empty values).")
        fill_val = mode_s.iloc[0]
    else:
        raise ValueError(
            f"Unsupported fill_missing strategy '{strategy}'. Allowed: constant, mean, median, mode."
        )

    if isinstance(df_out[column].dtype, pd.CategoricalDtype):
        df_out[column] = df_out[column].astype("object")
    df_out.loc[null_mask, column] = fill_val
    return df_out, {"affected_rows": null_count, "changed_cells": null_count, "nulls_created": 0, "rows_removed": 0}


def op_replace_values(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Replace values in column according to a validated mapping dict with dtype safety."""
    from app.transformations.registry import coerce_constant_for_type, infer_logical_type_from_dtype

    df_out = df.copy()
    if column not in df_out.columns:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    mapping = parameters.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("Parameter 'mapping' must be a non-empty dictionary.")

    s = df_out[column]
    is_text_col = pd.api.types.is_string_dtype(s.dtype) or pd.api.types.is_object_dtype(s.dtype)
    logical_type = infer_logical_type_from_dtype(s)
    changed_cells = 0
    affected_rows = 0

    for old_val, new_val in mapping.items():
        try:
            direct_match = (s == old_val).fillna(False).astype(bool)
        except (TypeError, ValueError):
            direct_match = pd.Series(False, index=s.index)
        str_match = (s.notna() & s.astype(str).eq(str(old_val))).fillna(False).astype(bool)
        mask = direct_match | str_match
        match_count = int(mask.sum())
        if match_count > 0:
            if new_val is None:
                coerced_new = pd.NA if not is_text_col else None
            elif not is_text_col:
                coerced_new = coerce_constant_for_type(new_val, logical_type, column_name=column)
                if pd.api.types.is_datetime64_any_dtype(s.dtype):
                    coerced_new = pd.Timestamp(coerced_new)
            else:
                coerced_new = new_val
            df_out.loc[mask, column] = coerced_new
            changed_cells += match_count
            affected_rows += match_count

    return df_out, {"affected_rows": affected_rows, "changed_cells": changed_cells, "nulls_created": 0, "rows_removed": 0}

def _parse_strict_boolean_series(s: pd.Series, column: str) -> pd.Series:
    """
    Strictly parse values into Pandas nullable 'boolean' dtype.
    Preserves missing/empty values as pd.NA and raises actionable ValueError on ambiguous values.
    """
    parsed_vals: List[Any] = []
    invalid_samples: List[str] = []

    for val in s.tolist():
        if val is None or (isinstance(val, float) and math.isnan(val)):
            parsed_vals.append(pd.NA)
            continue
        try:
            if pd.isna(val):
                parsed_vals.append(pd.NA)
                continue
        except (TypeError, ValueError):
            pass

        if isinstance(val, (bool, np.bool_)):
            parsed_vals.append(bool(val))
        elif isinstance(val, (int, np.integer)):
            if int(val) == 1:
                parsed_vals.append(True)
            elif int(val) == 0:
                parsed_vals.append(False)
            else:
                invalid_samples.append(repr(val))
        elif isinstance(val, (float, np.floating)):
            if math.isfinite(float(val)) and float(val) == 1.0:
                parsed_vals.append(True)
            elif math.isfinite(float(val)) and float(val) == 0.0:
                parsed_vals.append(False)
            else:
                invalid_samples.append(repr(val))
        elif isinstance(val, str):
            token = val.strip().lower()
            if token == "":
                parsed_vals.append(pd.NA)
            elif token in _TRUE_BOOL_TOKENS:
                parsed_vals.append(True)
            elif token in _FALSE_BOOL_TOKENS:
                parsed_vals.append(False)
            else:
                invalid_samples.append(repr(val))
        else:
            invalid_samples.append(repr(val))

        if len(invalid_samples) >= 5:
            break

    if invalid_samples:
        sample_str = ", ".join(invalid_samples[:5])
        raise ValueError(
            f"Cannot convert column '{column}' to boolean: ambiguous or invalid values found ({sample_str}). "
            f"Supported representations: true/false, 1/0, yes/no, y/n, t/f, on/off (empty values become null)."
        )

    return pd.Series(parsed_vals, index=s.index, dtype="boolean")


def _convert_to_nullable_int64(s: pd.Series) -> pd.Series:
    """Convert Series to nullable Int64 while preserving >2^53 integer precision and coercing inf/invalid to NA."""
    converted_vals: List[Any] = []
    for val in s.tolist():
        if val is None or (isinstance(val, float) and math.isnan(val)):
            converted_vals.append(pd.NA)
            continue
        try:
            if pd.isna(val):
                converted_vals.append(pd.NA)
                continue
        except (TypeError, ValueError):
            pass

        if isinstance(val, (bool, np.bool_)):
            converted_vals.append(pd.NA)
        elif isinstance(val, (int, np.integer)):
            converted_vals.append(int(val))
        elif isinstance(val, (float, np.floating)):
            fval = float(val)
            converted_vals.append(int(fval) if math.isfinite(fval) and fval.is_integer() else pd.NA)
        elif isinstance(val, str):
            stripped = val.strip()
            if not stripped:
                converted_vals.append(pd.NA)
                continue
            try:
                converted_vals.append(int(stripped))
                continue
            except ValueError:
                pass
            try:
                fval = float(stripped)
                converted_vals.append(int(fval) if math.isfinite(fval) and fval.is_integer() else pd.NA)
            except ValueError:
                converted_vals.append(pd.NA)
        else:
            converted_vals.append(pd.NA)

    return pd.Series(converted_vals, index=s.index, dtype="Int64")


def op_convert_type(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Convert column to target type (string, integer, float, boolean, date) with strict dtype safety."""
    df_out = df.copy()
    if column not in df_out.columns:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    target_type = str(parameters.get("target_type", "")).strip().lower()
    allowed_types = {"string", "integer", "float", "boolean", "date"}
    if target_type not in allowed_types:
        raise ValueError(f"Unsupported target_type '{target_type}'. Allowed: {allowed_types}")

    s_orig = df_out[column]
    initial_nulls = int(s_orig.isna().sum())

    if target_type == "string":
        df_out[column] = s_orig.where(s_orig.notna(), pd.NA).astype("string")
    elif target_type == "integer":
        df_out[column] = _convert_to_nullable_int64(s_orig)
    elif target_type == "float":
        converted = pd.to_numeric(s_orig, errors="coerce").replace([np.inf, -np.inf], np.nan)
        df_out[column] = converted.astype("Float64")
    elif target_type == "boolean":
        df_out[column] = _parse_strict_boolean_series(s_orig, column)
    elif target_type == "date":
        df_out[column] = pd.to_datetime(s_orig, format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")

    new_nulls = int(df_out[column].isna().sum())
    nulls_created = max(0, new_nulls - initial_nulls)
    changed_cells = int((s_orig.astype(str).fillna("") != df_out[column].astype(str).fillna("")).sum())

    return df_out, {"affected_rows": changed_cells, "changed_cells": changed_cells, "nulls_created": nulls_created, "rows_removed": 0}


def op_normalize_dates(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Standardize date representations in column to YYYY-MM-DD ISO format."""
    df_out = df.copy()
    if column not in df_out.columns:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    s = df_out[column]
    if not (_is_text_like_series(s) or pd.api.types.is_datetime64_any_dtype(s.dtype)):
        raise ValueError(
            f"Operation 'normalize_dates' requires a text or datetime column, "
            f"but column '{column}' has dtype '{s.dtype}'."
        )

    non_nulls = s.dropna()
    if len(non_nulls) == 0:
        return df_out, {"affected_rows": 0, "changed_cells": 0, "nulls_created": 0, "rows_removed": 0}

    str_vals = non_nulls.astype(str)
    parsed_dates = pd.to_datetime(str_vals, format="mixed", errors="coerce").dt.strftime("%Y-%m-%d")
    changed_mask = (str_vals != parsed_dates) & parsed_dates.notna()
    changed_cells = int(changed_mask.sum())
    nulls_created = int((parsed_dates.isna() & str_vals.notna()).sum())

    if isinstance(s.dtype, pd.CategoricalDtype) or pd.api.types.is_datetime64_any_dtype(s.dtype):
        df_out[column] = s.where(s.notna(), pd.NA).astype("object")
    df_out.loc[non_nulls.index, column] = parsed_dates
    return df_out, {"affected_rows": changed_cells, "changed_cells": changed_cells, "nulls_created": nulls_created, "rows_removed": 0}

def op_remove_duplicates(df: pd.DataFrame, column: str, parameters: Dict[str, Any]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Remove duplicate rows from dataset based on target column or all columns."""
    df_out = df.copy()
    initial_rows = len(df_out)

    subset = [column] if column and column in df_out.columns else None
    df_clean = df_out.drop_duplicates(subset=subset, keep='first')
    rows_removed = initial_rows - len(df_clean)

    return df_clean, {"affected_rows": rows_removed, "changed_cells": 0, "nulls_created": 0, "rows_removed": rows_removed}

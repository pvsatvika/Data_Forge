import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Optional
import pandas as pd
from fastapi import HTTPException, status
from app.config.settings import settings

XLSX_MAGIC_PREFIXES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
# Conservative limits sized for Render Free Web Service (512 MB RAM)
MAX_XLSX_ENTRIES = 500
MAX_XLSX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB
MAX_XLSX_COMPRESSION_RATIO = 100.0
_NUMERIC_MINUS_RE = re.compile(r"^\s*-\d+(\.\d+)?([eE][+-]?\d+)?\s*$")


def sanitize_filename(filename: str) -> str:
    """
    Sanitize filename to prevent path traversal attacks and unwanted control characters.
    Extracts only the basename and strips dangerous characters.
    """
    if not filename:
        return "unnamed_dataset"

    clean_name = Path(filename).name
    clean_name = re.sub(r"[\x00-\x1f\x7f]", "", clean_name)
    clean_name = clean_name.replace("..", "").replace("/", "").replace("\\", "")

    if not clean_name:
        return "unnamed_dataset"
    return clean_name


def validate_xlsx_archive(content: bytes) -> None:
    """
    Perform bounded ZIP archive safety validation before openpyxl parses an XLSX upload.
    Protects Render Free (512 MB RAM) from zip bombs, corrupt archives, encrypted entries,
    and path-traversal member names.
    """
    if not content.startswith(XLSX_MAGIC_PREFIXES):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded .xlsx file has an invalid file signature.",
        )

    try:
        with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
            infos = zf.infolist()
            if not infos:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Uploaded .xlsx archive is empty.",
                )

            if len(infos) > MAX_XLSX_ENTRIES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Uploaded .xlsx archive contains too many entries (max {MAX_XLSX_ENTRIES}).",
                )

            total_uncompressed = 0
            total_compressed = 0
            has_content_types = False
            has_xl_dir = False

            for info in infos:
                name = info.filename
                # Reject path traversal, absolute paths, or null bytes in ZIP members
                if "\x00" in name or name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Uploaded .xlsx archive contains unsafe member paths.",
                    )

                # Reject encrypted entries
                if info.flag_bits & 0x1:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Encrypted .xlsx archives are not supported.",
                    )

                uncomp = max(0, int(info.file_size))
                comp = max(0, int(info.compress_size))
                total_uncompressed += uncomp
                total_compressed += comp

                if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Uploaded .xlsx file expands beyond the safe uncompressed size limit (100MB).",
                    )

                # Reject extreme compression ratios (zip bomb protection)
                if uncomp > 1024 * 1024 and comp > 0 and (uncomp / comp) > MAX_XLSX_COMPRESSION_RATIO:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Uploaded .xlsx archive exceeds safe compression ratio limits.",
                    )
                if uncomp > 1024 * 1024 and comp == 0:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Uploaded .xlsx archive contains suspicious uncompressed metadata.",
                    )

                norm_name = name.replace("\\", "/").lower()
                if norm_name == "[content_types].xml":
                    has_content_types = True
                elif norm_name.startswith("xl/"):
                    has_xl_dir = True

            if total_compressed > 0 and total_uncompressed > 1024 * 1024:
                if (total_uncompressed / total_compressed) > MAX_XLSX_COMPRESSION_RATIO:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Uploaded .xlsx archive exceeds safe total compression ratio limits.",
                    )

            if not (has_content_types and has_xl_dir):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Uploaded .xlsx archive is missing required Excel workbook components.",
                )
    except HTTPException:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded .xlsx file is corrupt or malformed.",
        )


def validate_uploaded_file_header(
    filename: str,
    file_size: int,
    content: Optional[bytes] = None,
) -> str:
    """
    Validate extension, file size, non-emptiness, and magic-byte / archive safety.
    Returns normalized extension (.csv or .xlsx).
    Raises HTTPException on validation failure.
    """
    clean_name = sanitize_filename(filename)
    ext = Path(clean_name).suffix.lower()

    if ext not in settings.ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file extension '{ext}'. Only CSV (.csv) and Excel (.xlsx) files are supported.",
        )

    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty (0 bytes).",
        )

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if file_size > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File size exceeds maximum allowed limit of {settings.MAX_UPLOAD_SIZE_MB}MB.",
        )

    if content is not None:
        if ext == ".xlsx":
            validate_xlsx_archive(content)
        elif ext == ".csv" and b"\x00" in content[:8192]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded .csv file appears to contain binary data.",
            )

    return ext


def neutralize_csv_cell(value):
    """
    Neutralize spreadsheet formula injection payloads on cleaned CSV export.
    Prefixes values starting (optionally after whitespace/control characters) with
    '=', '+', '@', tab, carriage return, or non-numeric '-' with a leading single quote.
    Preserves legitimate negative numeric values (e.g. '-42.5', ' -10').
    """
    if not isinstance(value, str) or not value:
        return value
    first = value[0]
    if first in ("=", "+", "@", "\t", "\r", "\n"):
        return f"'{value}"
    stripped = value.lstrip(" \t\r\n")
    if stripped and stripped[0] in ("=", "+", "@"):
        return f"'{value}"
    if stripped and stripped[0] == "-" and not _NUMERIC_MINUS_RE.match(stripped):
        return f"'{value}"
    return value


def neutralize_csv_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """
    Return a copy of df with BOTH column headers and object/string cell values
    neutralized for safe CSV export. Never mutates source DataFrame or Parquet files.
    """
    df_safe = df.copy()
    df_safe.columns = [neutralize_csv_cell(str(col)) for col in df_safe.columns]
    for col in df_safe.columns:
        if pd.api.types.is_object_dtype(df_safe[col]) or pd.api.types.is_string_dtype(df_safe[col]):
            df_safe[col] = df_safe[col].map(neutralize_csv_cell)
    return df_safe


def calculate_sha256(content: bytes) -> str:
    """Calculate SHA-256 hash string for file content bytes."""
    return hashlib.sha256(content).hexdigest()

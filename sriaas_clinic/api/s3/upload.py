# sriaas_clinic/api/s3/upload.py
from time import monotonic
from .pending_proofs import is_new_encounter
import mimetypes
import re
import os
from datetime import datetime

import frappe
from frappe.utils.file_manager import get_file_path

from .client import get_s3_client, get_bucket
from .practitioner_images import is_practitioner_image, image_bucket, image_region


# --------------------------------------------------
# Logger
# --------------------------------------------------
def get_logger():
    logger = frappe.logger("sriaas_s3", allow_site=True)
    logger.setLevel("INFO")
    return logger


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def normalize_part(value: str) -> str:
    """
    Convert strings to lowercase kebab-case
    Example:
        "Patient Encounter" -> "patient-encounter"
    """
    if not value:
        return "misc"

    value = value.lower().strip()
    value = re.sub(r"[^\w\s-]", "", value)
    value = re.sub(r"[\s_]+", "-", value)
    return value


def normalize_filename(filename: str) -> str:
    """
    Normalize filename but preserve extension
    Example:
        male Patient.JPG → male-patient.jpg
    """
    if not filename:
        return "file"

    name, ext = os.path.splitext(filename)

    name = name.lower().strip()
    name = re.sub(r"[^\w\s-]", "", name)
    name = re.sub(r"[\s_]+", "-", name)

    return f"{name}{ext.lower()}"


def _get_company_abbr(file_doc):
    """
    Resolve company abbreviation from parent doc or user defaults
    """
    company = None

    parent = file_doc.attached_to_doctype
    name = file_doc.attached_to_name
    if parent and name and not is_new_encounter(parent, name):
        try:
            if frappe.db.has_column(parent, "company"):
                company = frappe.db.get_value(parent, name, "company")
        except Exception:
            pass

    if not company:
        company = frappe.defaults.get_user_default("Company")

    if company:
        return frappe.get_cached_value("Company", company, "abbr")

    return "MISC"


def _get_max_upload_bytes():
    max_mb = frappe.conf.get("aws_s3_max_mb")
    if not max_mb:
        return None

    try:
        max_mb = float(max_mb)
    except (TypeError, ValueError):
        return None

    if max_mb <= 0:
        return None

    return int(max_mb * 1024 * 1024)


# --------------------------------------------------
# Core Upload Function
# --------------------------------------------------

def upload_file_to_s3(file_doc):
    """
    Upload a local Frappe File to S3 and return the S3 key.

    Safe Features:
    - Works only if S3 config exists
    - Skips remote files
    - Validates local file existence
    - Adds metadata
    - Never breaks system (fallback-safe)
    """

    logger = get_logger()
    public_profile = is_practitioner_image(file_doc)
    s3 = get_s3_client(region=image_region() if public_profile else None, upload=True)
    bucket = image_bucket() if public_profile else get_bucket()

    # --------------------------------------------------
    # ✅ SAFE CHECK (S3 disabled fallback)
    # --------------------------------------------------
    if not s3 or not bucket:
        logger.info("S3_DISABLED → skipping upload")
        return None

    # --------------------------------------------------
    # Skip if already remote or S3
    # --------------------------------------------------
    if not file_doc.file_url or file_doc.file_url.startswith(("s3://", "http")):
        if file_doc.file_url and file_doc.file_url.startswith("s3://"):
            return file_doc.file_url.replace("s3://", "", 1)
        return None
    
    # --------------------------------------------------
    # Normalize S3 path
    # --------------------------------------------------
    raw_prefix = frappe.conf.get("aws_s3_prefix") or _get_company_abbr(file_doc)

    prefix = normalize_part(raw_prefix)
    doctype = normalize_part(file_doc.attached_to_doctype or "misc")
    filename = normalize_filename(file_doc.file_name or file_doc.name)

    date = datetime.utcnow().strftime("%Y%m%d")

    try:
        # --------------------------------------------------
        # Local file path
        # --------------------------------------------------
        local_path = get_file_path(file_doc.file_url)

        if not local_path or not os.path.exists(local_path):
            logger.error(
                f"FILE_NOT_FOUND | file={file_doc.name} | path={local_path}"
            )
            return None

        max_bytes = _get_max_upload_bytes()
        file_size = os.path.getsize(local_path)
        if max_bytes and file_size > max_bytes:
            logger.error(
                f"S3_UPLOAD_TOO_LARGE | file={file_doc.name} | size={file_size} | max={max_bytes}"
            )
            return None

        # --------------------------------------------------
        # Content type
        # --------------------------------------------------
        content_type, _ = mimetypes.guess_type(local_path)
        content_type = content_type or "application/octet-stream"

        # --------------------------------------------------
        # Final S3 key
        # --------------------------------------------------
        key = (f"{prefix}/doctor/{file_doc.name}_{filename}" if public_profile
               else f"{prefix}/{doctype}/{date}/{file_doc.name}_{filename}")

        # --------------------------------------------------
        # Upload
        # --------------------------------------------------
        started = monotonic()
        with open(local_path, "rb") as f:
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=f,
                ContentType=content_type,

                # 🔥 Optional: enable public access if needed later
                # ACL="public-read",

                Metadata={
                    "doctype": file_doc.attached_to_doctype or "",
                    "docname": file_doc.attached_to_name or "",
                    "uploaded_by": frappe.session.user or "system",
                }
            )

        uploaded = monotonic()
        metadata = s3.head_object(Bucket=bucket, Key=key)
        if metadata.get("ContentLength") != file_size:
            logger.error("S3_UPLOAD_SIZE_MISMATCH")
            return None
        logger.info(
            f"S3_UPLOAD_SUCCESS | file={file_doc.name} | put_ms={int((uploaded-started)*1000)}"
            f" | head_ms={int((monotonic()-uploaded)*1000)}"
        )

        return key

    except Exception:
        logger.error(
            f"S3_UPLOAD_FAILED | file={file_doc.name}\n{frappe.get_traceback()}"
        )
        return None

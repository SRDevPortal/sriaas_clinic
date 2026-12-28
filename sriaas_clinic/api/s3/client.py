# sriaas_clinic/api/s3/client.py
import frappe
import boto3
from .utils import is_s3_enabled


def get_s3_client(region=None, *, upload=False):
    if not is_s3_enabled():
        return None

    try:
        options = {}
        if upload:
            from botocore.config import Config
            options["config"] = Config(
                connect_timeout=3, read_timeout=15,
                retries={"mode": "standard", "total_max_attempts": 2},
            )
        return boto3.client(
            "s3",
            aws_access_key_id=frappe.conf.get("aws_s3_access_key_id"),
            aws_secret_access_key=frappe.conf.get("aws_s3_secret_access_key"),
            region_name=region or frappe.conf.get("aws_s3_region"),
            **options,
        )
    except Exception:
        frappe.log_error(frappe.get_traceback(), "S3_CLIENT_INIT_FAILED")
        return None


def get_bucket():
    if not is_s3_enabled():
        return None

    bucket = frappe.conf.get("aws_s3_bucket")

    if not bucket:
        frappe.log_error("Missing aws_s3_bucket", "S3_CONFIG_ERROR")
        return None

    return bucket

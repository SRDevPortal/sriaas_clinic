"""Index the draft-invoice guard without forcing a blocking table copy."""
import frappe

from sriaas_clinic.maintenance.invoice_index import review


def execute():
    if frappe.db.db_type == "mariadb" and review()["status"] == "missing":
        review(apply=True)

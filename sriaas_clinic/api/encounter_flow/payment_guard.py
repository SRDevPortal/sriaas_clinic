"""Reject ambiguous payment rows before encounter billing creates documents."""

import frappe
from frappe.utils import flt


def validate_billing_payments(rows):
    seen = set()
    for row in rows:
        if flt(row.get("mmp_paid_amount")) <= 0:
            continue
        if row.get("mmp_payment_entry"):
            frappe.throw(
                "This encounter already has a linked Payment Entry. "
                "Review its allocation before creating another invoice or payment."
            )

        intent = row.get("mmp_payment_intent")
        provider_id = row.get("mmp_provider_payment_id")
        gateway = row.get("mmp_gateway") or row.get("mmp_mode_of_payment") or ""
        keys = []
        if intent:
            keys.append(("intent", intent))
        # Manual payments without a gateway identity may legitimately share a
        # reference. Only deduplicate provider-backed transaction references.
        if provider_id or (intent and row.get("mmp_reference_no")):
            keys.append(("transaction", gateway, provider_id or row.get("mmp_reference_no")))
        if any(key in seen for key in keys):
            frappe.throw(
                "Duplicate gateway payment rows found in this encounter. "
                "Review and remove the duplicate rows before billing."
            )
        seen.update(keys)

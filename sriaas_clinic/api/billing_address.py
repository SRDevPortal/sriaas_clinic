"""Submission-only billing address requirements shared by invoices and encounters."""
import frappe
from frappe import _
from frappe.utils import cint


def _patient_customer(patient):
    return frappe.db.get_value("Patient", patient, "customer") if patient else None


def _valid_address(name, customer, patient=None):
    if not name or not customer or not frappe.db.exists("Address", name):
        return False
    address = frappe.get_doc("Address", name)
    links = address.get("links") or []
    if cint(address.get("disabled")) or cint(address.get("is_your_company_address")):
        return False
    if any(row.get("link_doctype") == "Company" for row in links):
        return False
    if not all(address.get(field) for field in ("address_line1", "city", "country")):
        return False
    customers = {row.get("link_name") for row in links if row.get("link_doctype") == "Customer"}
    if customer in customers:
        return True
    # A patient-only address is valid only for that patient's actual linked customer.
    return bool(
        not customers and patient and _patient_customer(patient) == customer
        and any(row.get("link_doctype") == "Patient" and row.get("link_name") == patient for row in links)
    )


def validate_sales_invoice(doc, method=None):
    """Registered only on before_submit; drafts and unrelated saves stay allowed."""
    if not _valid_address(doc.get("customer_address"), doc.get("customer"), doc.get("patient")):
        frappe.throw(
            _("Please select a valid Customer Address linked to Customer {0} before submitting.")
            .format(frappe.bold(doc.get("customer") or "")),
            title=_("Customer Address Required"),
        )


def requires_encounter_address(doc):
    return (
        str(doc.get("sr_encounter_type") or "").strip().lower() in {"order", "appointment"}
        and bool(doc.get("sr_pe_order_items"))
    )


def resolve_encounter_address(doc):
    patient = doc.get("patient")
    customer = _patient_customer(patient)
    if not customer:
        frappe.throw(
            _("Please link Patient {0} to a Customer and add a valid address before submitting this Encounter.")
            .format(frappe.bold(patient or "")), title=_("Customer Address Required"),
        )
    primary = frappe.db.get_value("Customer", customer, "customer_primary_address")
    if _valid_address(primary, customer, patient):
        return customer, primary

    candidates = set()
    for doctype, name in (("Customer", customer), ("Patient", patient)):
        if name:
            candidates.update(frappe.get_all(
                "Dynamic Link",
                filters={"parenttype": "Address", "parentfield": "links",
                         "link_doctype": doctype, "link_name": name},
                pluck="parent",
            ))
    if candidates:
        addresses = frappe.get_all(
            "Address", filters={"name": ["in", sorted(candidates)], "disabled": 0},
            fields=["name"], order_by="is_primary_address desc, creation asc, name asc",
        )
        for address in addresses:
            if _valid_address(address.name, customer, patient):
                return customer, address.name
    frappe.throw(
        _("Please add or link a valid address for Patient {0} / Customer {1} before submitting this Encounter.")
        .format(frappe.bold(patient or ""), frappe.bold(customer)),
        title=_("Customer Address Required"),
    )


def validate_encounter(doc, method=None):
    if requires_encounter_address(doc):
        customer, address = resolve_encounter_address(doc)
        doc.flags.validated_billing_address = {"customer": customer, "address": address}


def set_encounter_invoice_address(encounter, invoice):
    if not requires_encounter_address(encounter):
        return
    selected = encounter.flags.get("validated_billing_address")
    if not selected:
        customer, address = resolve_encounter_address(encounter)
        selected = {"customer": customer, "address": address}
    if (
        selected["customer"] != invoice.customer
        or _patient_customer(encounter.get("patient")) != invoice.customer
        or not _valid_address(selected["address"], invoice.customer, encounter.get("patient"))
    ):
        frappe.throw(_("Patient/Customer address changed. Please retry Encounter submission."))
    invoice.customer_address = selected["address"]

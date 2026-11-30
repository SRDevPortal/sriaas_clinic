"""Administrator-only company Address mutations, including persisted links.

Document hooks intentionally do not bypass ignore_permissions: integrations that
maintain company addresses must execute as Administrator. Direct SQL/db_set is
outside document lifecycle enforcement.
"""
import frappe
from frappe import _
from frappe.utils import cint


def _stored_company_address(name):
    if not name:
        return False
    return bool(
        cint(frappe.db.get_value("Address", name, "is_your_company_address"))
        or frappe.db.exists("Dynamic Link", {
            "parenttype": "Address", "parentfield": "links", "parent": name,
            "link_doctype": "Company",
        })
    )


def is_company_address(doc):
    return bool(
        cint(doc.get("is_your_company_address"))
        or any(link.get("link_doctype") == "Company" for link in (doc.get("links") or []))
        or _stored_company_address(doc.get("name"))
    )


def has_permission(doc, ptype, user=None, **kwargs):
    if (user or frappe.session.user) == "Administrator":
        return None  # Leave standard permissions in charge.
    if ptype in {"write", "create", "delete", "submit", "cancel", "amend"} and is_company_address(doc):
        return False
    return None


def guard(doc, method=None):
    if frappe.session.user != "Administrator" and is_company_address(doc):
        frappe.throw(_("Only Administrator can modify company addresses."), frappe.PermissionError)


def before_rename(doc, method=None, old=None, new=None, merge=False):
    guard(doc)
    if frappe.session.user != "Administrator" and merge and _stored_company_address(new):
        frappe.throw(_("Only Administrator can modify company addresses."), frappe.PermissionError)

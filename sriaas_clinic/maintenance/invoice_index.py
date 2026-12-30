"""Read-only by default. Share the billing index definition with the v15 patch."""
import frappe

INDEX = "idx_sr_invoice_status_encounter"


def review(apply=False):
    if type(apply) is not bool or frappe.db.db_type != "mariadb":
        raise ValueError("Requires MariaDB and a boolean apply argument")
    if not frappe.db.table_exists("Sales Invoice") or not frappe.db.has_column("Sales Invoice", "source_encounter"):
        if apply:
            raise RuntimeError("Missing Sales Invoice.source_encounter")
        return {"status": "missing_column"}

    indexes = {}
    for row in frappe.db.sql("SHOW INDEX FROM `tabSales Invoice`", as_dict=True):
        parts = indexes.setdefault(row.Key_name, {})
        if row.Index_type == "BTREE" and row.get("Ignored") != "YES" and row.Sub_part is None:
            parts[row.Seq_in_index] = row.Column_name
    for name, parts in indexes.items():
        if parts.get(1) == "docstatus" and parts.get(2) == "source_encounter":
            return {"status": "covered", "index": name}
    if any(name.lower() == INDEX for name in indexes):
        raise RuntimeError(f"Unexpected definition for {INDEX}. Inspect before migrating.")
    if not apply:
        return {"status": "missing", "index": INDEX}

    frappe.db.sql_ddl(f"""
        ALTER TABLE `tabSales Invoice` WAIT 5
        ADD INDEX `{INDEX}` (`docstatus`, `source_encounter`),
        ALGORITHM=INPLACE, LOCK=NONE
    """)
    result = review()
    if result["status"] != "covered":
        raise RuntimeError("Invoice index verification failed")
    return {"status": "added", "index": result["index"]}

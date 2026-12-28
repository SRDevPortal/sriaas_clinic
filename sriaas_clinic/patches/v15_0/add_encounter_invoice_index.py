"""Index the draft-invoice guard without forcing a blocking table copy."""

import frappe


INDEX = "idx_sr_invoice_status_encounter"


def execute():
    if frappe.db.db_type != "mariadb" or not frappe.db.table_exists("Sales Invoice"):
        return
    if not frappe.db.has_column("Sales Invoice", "source_encounter"):
        return

    indexes = frappe.db.sql("""
        SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)
        FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tabSales Invoice'
          AND INDEX_TYPE = 'BTREE' AND SEQ_IN_INDEX <= 2
        GROUP BY INDEX_NAME
    """)
    if any(columns == "docstatus,source_encounter" for _, columns in indexes):
        return
    if any(name == INDEX for name, _ in indexes):
        raise RuntimeError(f"Unexpected columns for {INDEX}. Inspect the existing index before migrating.")

    # Bound the metadata lock wait. If online DDL is unavailable, fail the
    # migration explicitly rather than silently falling back to a table copy.
    frappe.db.sql_ddl(f"""
        ALTER TABLE `tabSales Invoice` WAIT 5
        ADD INDEX `{INDEX}` (`docstatus`, `source_encounter`),
        ALGORITHM=INPLACE, LOCK=NONE
    """)

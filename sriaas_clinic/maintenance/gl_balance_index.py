"""Optional MariaDB index for ERPNext account-currency balances.

Run via bench execute in a maintenance window. No request or migration calls this.
"""
import frappe


INDEX = "idx_sr_gl_account_balance"
FIELDS = ("account", "is_cancelled", "posting_date", "debit_in_account_currency", "credit_in_account_currency")


def _matching_index(rows):
    indexes = {}
    for row in rows:
        parts = indexes.setdefault(row.Key_name, {})
        if row.Index_type == "BTREE" and row.get("Ignored") != "YES" and row.Sub_part is None:
            parts[row.Seq_in_index] = row.Column_name
    for name, parts in indexes.items():
        # Equality predicates can swap places. Both amounts must be available
        # from the index after the posting date range for a covering scan.
        if ({parts.get(1), parts.get(2)} == set(FIELDS[:2])
                and parts.get(3) == FIELDS[2]
                and set(FIELDS[3:]).issubset(parts.values())):
            return name
    if any(name.lower() == INDEX for name in indexes):
        raise RuntimeError(f"Unexpected definition for {INDEX}. Inspect the existing index.")
    return None


def review(apply=False):
    """Inspect by default. Only an explicit boolean True permits online DDL."""
    if type(apply) is not bool or frappe.db.db_type != "mariadb":
        raise ValueError("Requires MariaDB and a boolean apply argument")
    columns = {row[0] for row in frappe.db.sql("SHOW COLUMNS FROM `tabGL Entry`")}
    missing = sorted(set(FIELDS) - columns)
    if missing:
        if apply:
            raise RuntimeError("Missing GL Entry columns: " + ", ".join(missing))
        return {"status": "missing_columns", "columns": missing}

    existing = _matching_index(frappe.db.sql("SHOW INDEX FROM `tabGL Entry`", as_dict=True))
    if existing:
        return {"status": "covered", "index": existing}
    if not apply:
        return {"status": "missing", "index": INDEX}

    fields = ", ".join(f"`{field}`" for field in FIELDS)
    frappe.db.sql_ddl(f"""ALTER TABLE `tabGL Entry` WAIT 5
        ADD INDEX `{INDEX}` ({fields}), ALGORITHM=INPLACE, LOCK=NONE""")
    if review()["status"] != "covered":
        raise RuntimeError("GL Entry account balance index verification failed")
    return {"status": "added", "index": INDEX}

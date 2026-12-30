"""Optional Patient Encounter list indexes. Bench-only and read-only by default."""
import frappe


INDEXES = {
    "id": ("idx_pe_id_modified", ("sr_pe_id", "modified")),
    "team": ("idx_pe_team_filters", ("team", "sr_sales_type", "sr_encounter_type",
                                     "sr_encounter_place", "sr_pe_deptt", "modified")),
    "status": ("idx_pe_dept_status", ("sr_encounter_type", "sr_encounter_place",
                                      "sr_pe_deptt", "sr_encounter_status", "modified")),
}


def review(apply_to=None):
    if frappe.db.db_type != "mariadb":
        raise ValueError("Requires MariaDB")
    if apply_to is not None and (not isinstance(apply_to, list) or not apply_to
                                 or any(k not in INDEXES for k in apply_to)):
        raise ValueError("Select one or more of id, team, status")
    columns = {r[0] for r in frappe.db.sql("SHOW COLUMNS FROM `tabPatient Encounter`")}
    found = {}
    names = set()
    for row in frappe.db.sql("SHOW INDEX FROM `tabPatient Encounter`", as_dict=True):
        names.add(row.Key_name)
        if row.Index_type == "BTREE" and row.get("Ignored") != "YES":
            found.setdefault(row.Key_name, {})[row.Seq_in_index] = (
                row.Column_name if row.Sub_part is None else None
            )
    existing = [tuple(c[i] for i in sorted(c)) for c in found.values()]
    status, changes = {}, []
    for key, (name, fields) in INDEXES.items():
        if not columns.issuperset(fields):
            status[key] = "missing_columns"
        elif any(cols[:len(fields)] == fields for cols in existing):
            status[key] = "covered"
        elif name in names:
            status[key] = "name_conflict"
        else:
            status[key] = "missing"
            if apply_to and key in apply_to:
                changes.append(f"ADD INDEX `{name}` ({', '.join(fields)})")
    blocked = [key for key in apply_to or [] if status[key] in ("missing_columns", "name_conflict")]
    if blocked:
        raise ValueError("Cannot apply requested encounter indexes for " + ", ".join(blocked))
    if changes:
        frappe.db.sql("ALTER TABLE `tabPatient Encounter` WAIT 5 " + ", ".join(changes)
                      + ", ALGORITHM=INPLACE, LOCK=NONE")
        return review()
    return status

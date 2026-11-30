"""Manual Place of Supply repair. Never registered in patches.txt.

One-command repair on the bench hosting the intended site:
  bench --site SITE execute sriaas_clinic.patches.repair_place_of_supply.auto_fix
    --kwargs '{"company":"COMPANY","address_basis":"Billing Address"}'

Join the command and --kwargs on one line (or use shell line continuation).
auto_fix uses the explicitly supplied historical address basis, fills only eligible
missing values, and reports exceptions. No CSV approval or full backup is required.
It processes 250 matching invoices per batch by default (batch_size: 1..1000).
Each batch has a targeted_backup.json and per-invoice journal files.
The parent run has batches.json and summary.json; rollback accepts its run_id.
It never uses OFFSET pagination on the shrinking set of missing invoices.
This field-level backup is for this repair only, not full disaster recovery.
The returned run_id can be passed to rollback. No automatic bench migrate hook.

Optional manual preview/review workflow:
  bench --site SITE execute sriaas_clinic.patches.repair_place_of_supply.preview \
    --kwargs '{"company":"COMPANY","address_basis":"Billing Address"}'

Review private/pos_repair/RUN_ID/review.csv and set approved=yes only for reviewed
eligible rows. Do not edit proposed values. Historical address-selection rules must
be checked by the reviewer; today's Accounts Settings is not historical evidence.

  bench --site SITE backup
  bench --site SITE execute sriaas_clinic.patches.repair_place_of_supply.apply \
    --kwargs '{"run_id":"RUN_ID","backup_file":"BACKUP_FILENAME.sql.gz","limit":10}'

backup_file is optional; when supplied it must exist in this site's private/backups.
A verified targeted backup is always created automatically.
Omit limit to process all remaining approved rows. Repeat runs skip corrected rows.
  bench --site SITE execute sriaas_clinic.patches.repair_place_of_supply.rollback \
    --kwargs '{"run_id":"RUN_ID"}'

Only place_of_supply is changed. No save hooks, tax calculation, or GSTIN changes.
Each invoice is a separate transaction with a durable write-ahead audit file.
Rollback refuses records modified after repair. A pending journal entry can mean a
crash before OR after commit; rerunning apply or rollback reconciles the value.
"""
import csv
import fcntl
import html
import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import frappe

FIELDS = [
    "name", "company", "creation", "posting_date", "modified", "docstatus",
    "place_of_supply", "company_gstin", "customer_address", "address_display",
    "shipping_address_name", "shipping_address", "gst_category", "is_return",
    "is_opening",
]
CSV_FIELDS = [
    "invoice", "approved", "eligible", "reason", "proposed", "posting_date",
    "modified", "company_gstin", "address_basis", "address",
    "saved_address", "current_state", "current_code",
]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _plain(value):
    return html.unescape(re.sub(r"<[^>]+>", "\n", value or "")).strip()


def _snapshot(doc):
    return {key: str(doc.get(key)) if doc.get(key) is not None else None for key in FIELDS}


def _proposal(doc, address, basis, valid_options):
    if doc.get("place_of_supply"):
        return None, "Already populated"
    if doc.get("is_return") or doc.get("is_opening") == "Yes":
        return None, "Return/opening invoice requires separate review"
    if doc.get("gst_category") not in ("Unregistered", "Registered Regular"):
        return None, "Special or missing GST category requires separate review"
    if not address or address.get("country") != "India":
        return None, "Missing or non-domestic address"
    state = (address.get("gst_state") or "").strip()
    code = str(address.get("gst_state_number") or "").strip()
    proposed = f"{code}-{state}"
    if proposed not in valid_options:
        return None, "Invalid GST state/code"
    saved = doc.get("address_display" if basis == "Billing Address" else "shipping_address")
    matches = re.findall(r"([^\n,]+),\s*State Code:\s*(\d{2})\b", _plain(saved), re.I)
    if len(matches) != 1 or matches[0][0].strip().casefold() != state.casefold() or matches[0][1] != code:
        return None, "Saved invoice address does not unambiguously match current GST state/code"
    return proposed, "Saved and current address agree; reviewer must confirm historical address basis"


def _write(path, value):
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        os.chmod(temp, 0o600)
        json.dump(value, handle, indent=2, default=str)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    fd = os.open(str(path.parent), os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _folder(run_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id or ""):
        raise ValueError("Invalid run_id")
    folder = Path(frappe.get_site_path("private", "pos_repair", run_id))
    if not folder.is_dir():
        raise ValueError("Run does not exist on this site")
    return folder


@contextmanager
def _locked(folder):
    with (folder / ".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def preview(company, address_basis, batch_size=None, after_name=None, upper_name=None):
    """Read-only database scan. Writes private JSON evidence and approval CSV."""
    if address_basis not in ("Billing Address", "Shipping Address"):
        raise ValueError("Explicit address_basis must be Billing Address or Shipping Address")
    if frappe.db.get_value("Company", company, "country") != "India":
        raise ValueError("This repair only supports an Indian company")
    from india_compliance.gst_india.utils import get_place_of_supply_options

    valid_options = set(get_place_of_supply_options(as_list=True))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:8]
    folder = Path(frappe.get_site_path("private", "pos_repair", run_id))
    folder.mkdir(parents=True, mode=0o700)
    filters = [
        ["company", "=", company], ["docstatus", "=", 1],
        ["place_of_supply", "is", "not set"],
    ]
    if after_name is not None:
        filters.append(["name", ">", after_name])
    if upper_name is not None:
        filters.append(["name", "<=", upper_name])
    docs = frappe.get_all(
        "Sales Invoice", filters=filters, fields=FIELDS, order_by="name asc",
        limit_page_length=_batch_size(batch_size) if batch_size is not None else 0,
    )
    rows, records = [], {}
    addresses = {}
    for doc in docs:
        address_name = doc.get("customer_address" if address_basis == "Billing Address" else "shipping_address_name")
        if address_name not in addresses:
            addresses[address_name] = frappe.db.get_value(
                "Address", address_name,
                ["country", "gst_state", "gst_state_number", "modified"], as_dict=True,
            ) if address_name else None
        address = addresses[address_name]
        proposed, reason = _proposal(doc, address, address_basis, valid_options)
        records[doc.name] = {
            "snapshot": _snapshot(doc), "proposed": proposed,
            "address": address_name, "address_snapshot": json.loads(json.dumps(address, default=str)),
        }
        rows.append({
            "invoice": doc.name, "approved": "no", "eligible": "yes" if proposed else "no",
            "reason": reason, "proposed": proposed or "", "posting_date": doc.posting_date,
            "modified": doc.modified, "company_gstin": doc.company_gstin or "",
            "address_basis": address_basis, "address": address_name or "",
            "saved_address": _plain(doc.get("address_display" if address_basis == "Billing Address" else "shipping_address")),
            "current_state": (address or {}).get("gst_state", ""),
            "current_code": (address or {}).get("gst_state_number", ""),
        })
    _write(folder / "manifest.json", {
        "site": frappe.local.site, "company": company, "created": _now(),
        "address_basis": address_basis, "records": records,
    })
    with (folder / "review.csv").open("w", newline="", encoding="utf-8") as handle:
        os.chmod(folder / "review.csv", 0o600)
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return {"run_id": run_id, "total": len(rows),
            "eligible": sum(row["eligible"] == "yes" for row in rows),
            "review_file": str(folder / "review.csv"),
            "last_invoice": docs[-1].name if docs else None}


def _load(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest["site"] != frappe.local.site:
        raise ValueError("Manifest belongs to another site")
    return manifest


def _backup(name):
    root = Path(frappe.get_site_path("private", "backups")).resolve()
    path = (root / name).resolve()
    if root not in path.parents or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("backup_file must be a nonempty file inside this site's private/backups")
    return str(path)


def _batch_size(value):
    if isinstance(value, bool) or not str(value).isdigit() or not 1 <= int(value) <= 1000:
        raise ValueError("batch_size must be an integer between 1 and 1000")
    return int(value)


def _new_auto_run(company, address_basis):
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:8]
    folder = Path(frappe.get_site_path("private", "pos_repair", run_id))
    folder.mkdir(parents=True, mode=0o700)
    _write(folder / "manifest.json", {
        "site": frappe.local.site, "company": company, "address_basis": address_basis,
        "created": _now(), "mode": "batched_automatic",
    })
    return run_id, folder


def auto_fix(company, address_basis, batch_size=250):
    """Bounded-memory repair using name cursors, batch backups and per-invoice logs."""
    batch_size = _batch_size(batch_size)
    if address_basis not in ("Billing Address", "Shipping Address"):
        raise ValueError("Explicit address_basis must be Billing Address or Shipping Address")
    if frappe.db.get_value("Company", company, "country") != "India":
        raise ValueError("This repair only supports an Indian company")
    # Fix the upper bound before writes so this run cannot chase newly arriving names.
    upper = frappe.get_all(
        "Sales Invoice",
        filters={"company": company, "docstatus": 1, "place_of_supply": ["is", "not set"]},
        fields=["name"], order_by="name desc", limit_page_length=1,
    )
    run_id, folder = _new_auto_run(company, address_basis)
    batches = []
    summary = {
        "run_id": run_id, "batch_size": batch_size, "total": 0, "eligible": 0,
        "applied": 0, "errors": 0, "skipped": 0, "ineligible": 0,
        "batches": 0, "mode": "automatic", "status": "running",
        "report_directory": str(folder),
    }
    with _locked(folder):
        _write(folder / "batches.json", batches)
        _write(folder / "summary.json", summary)
        after_name = None
        while upper:
            report = preview(company, address_basis, batch_size=batch_size,
                             after_name=after_name, upper_name=upper[0]["name"])
            if not report["total"]:
                break
            # Record the child run durably BEFORE any writes, for crash recovery.
            batches.append(report["run_id"])
            _write(folder / "batches.json", batches)
            result = _apply(report["run_id"], automatic=True)
            for field in ("total", "eligible"):
                summary[field] += report[field]
            for field in ("applied", "errors", "skipped"):
                summary[field] += result[field]
            ineligible = report["total"] - report["eligible"]
            summary["ineligible"] += ineligible
            summary["skipped"] += ineligible
            summary["batches"] += 1
            _write(folder / "summary.json", summary)
            after_name = report["last_invoice"]
            if report["total"] < batch_size:
                break
        summary["status"] = "complete" if not summary["errors"] else "complete_with_errors"
        _write(folder / "summary.json", summary)
    return summary


def apply(run_id, backup_file=None, limit=None):
    """Manual workflow: apply approved CSV rows, with an automatic targeted backup."""
    return _apply(run_id, backup_file=backup_file, limit=limit)


def _targeted_backup(folder, manifest):
    # Immutable source evidence: preserves null versus empty string and address basis.
    path = folder / "targeted_backup.json"
    if not path.exists():
        _write(path, manifest)
    if json.loads(path.read_text(encoding="utf-8")) != manifest:
        raise ValueError("Targeted backup verification failed")
    return str(path)


def _apply(run_id, backup_file=None, limit=None, automatic=False):
    external_backup = _backup(backup_file) if backup_file else None
    if limit is not None and int(limit) <= 0:
        raise ValueError("limit must be positive")
    folder = _folder(run_id)
    with _locked(folder):
        manifest = _load(folder)
        if automatic:
            approved = [
                {"invoice": name, "proposed": record["proposed"]}
                for name, record in manifest["records"].items() if record["proposed"]
            ]
        else:
            with (folder / "review.csv").open(newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
            approved = [row for row in rows if row["approved"].strip().lower() == "yes"]
        names = [row["invoice"] for row in approved]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate approved invoice")
        for row in approved:
            record = manifest["records"].get(row["invoice"])
            if not record or not record["proposed"] or row["proposed"] != record["proposed"]:
                raise ValueError("Unrecognized/ineligible invoice or edited proposal: " + row["invoice"])
        backup = _targeted_backup(folder, manifest)
        journal = _Journal(folder)
        results = {}
        processed = 0
        for row in approved:
            name = row["invoice"]
            record = manifest["records"][name]
            if journal.get(name, {}).get("status") == "rolled_back":
                results[name] = "Previously rolled back; generate a new preview"
                continue
            if limit is not None and processed >= int(limit):
                break
            try:
                frappe.db.begin()
                current = frappe.db.sql(
                    "select * from `tabSales Invoice` where name=%s for update", (name,), as_dict=True,
                )
                if not current:
                    raise ValueError("Invoice missing")
                snapshot = _snapshot(current[0])
                if snapshot["place_of_supply"] == record["proposed"] and name in journal:
                    frappe.db.rollback()
                    results[name] = "Already applied"
                    continue
                if snapshot != record["snapshot"]:
                    raise ValueError("Invoice changed since preview")
                address = frappe.db.get_value(
                    "Address", record["address"],
                    ["country", "gst_state", "gst_state_number", "modified"], as_dict=True,
                )
                if json.loads(json.dumps(address, default=str)) != record["address_snapshot"]:
                    raise ValueError("Address changed since preview")
                journal[name] = {
                    "status": "pending", "old": snapshot["place_of_supply"],
                    "new": record["proposed"], "snapshot": snapshot,
                    "time": _now(), "user": frappe.session.user, "backup": backup,
                    "external_backup": external_backup, "mode": "automatic" if automatic else "reviewed",
                }
                journal.save(name)
                frappe.db.set_value("Sales Invoice", name, "place_of_supply", record["proposed"], update_modified=False)
                if frappe.db.get_value("Sales Invoice", name, "place_of_supply") != record["proposed"]:
                    raise ValueError("Verification failed")
                frappe.db.commit()
                processed += 1
                journal[name]["status"] = "applied"
                journal.save(name)
                results[name] = "Applied"
            except Exception as exc:
                frappe.db.rollback()
                results[name] = "Error: " + str(exc)
        _write(folder / "apply_results.json", {"time": _now(), "results": results})
        return {"backup_file": backup, "applied": processed, "errors": sum(v.startswith("Error:") for v in results.values()),
                "skipped": sum(v != "Applied" and not v.startswith("Error:") for v in results.values()),
                "results_file": str(folder / "apply_results.json")}


class _Journal:
    """New journals write one small file per invoice; retain old-run compatibility."""

    def __init__(self, folder):
        self.folder = folder
        self.legacy_path = folder / "journal.json"
        self.legacy = (json.loads(self.legacy_path.read_text())
                       if self.legacy_path.exists() else None)
        self.cache = {}
        self.directory = folder / "journal"
        self.directory.mkdir(mode=0o700, exist_ok=True)

    def path(self, name):
        return self.directory / (hashlib.sha256(name.encode()).hexdigest() + ".json")

    def get(self, name, default=None):
        if self.legacy is not None:
            return self.legacy.get(name, default)
        path = self.path(name)
        if not path.exists():
            return default
        item = json.loads(path.read_text())
        if item["invoice"] != name:
            raise ValueError("Journal invoice mismatch")
        return item["entry"]

    def __contains__(self, name):
        return self.get(name) is not None

    def __getitem__(self, name):
        return self.cache.get(name) or self.get(name)

    def __setitem__(self, name, entry):
        self.cache = {name: entry}

    def save(self, name):
        entry = self[name]
        if self.legacy is not None:
            self.legacy[name] = entry
            _write(self.legacy_path, self.legacy)
        else:
            _write(self.path(name), {"invoice": name, "entry": entry})

    def items(self):
        if self.legacy is not None:
            yield from self.legacy.items()
        else:
            for path in self.directory.glob("*.json"):
                item = json.loads(path.read_text())
                yield item["invoice"], item["entry"]


def rollback(run_id):
    """Rollback either a legacy/manual run or a batched automatic run."""
    folder = _folder(run_id)
    with _locked(folder):
        manifest = _load(folder)
        if manifest.get("mode") != "batched_automatic":
            return _rollback_one(folder)
        batches = json.loads((folder / "batches.json").read_text())
        summary = {"batches": 0, "restored": 0, "errors": 0}
        for batch in reversed(batches):
            result = rollback(batch)
            summary["batches"] += 1
            summary["restored"] += result["restored"]
            summary["errors"] += result["errors"]
            _write(folder / "rollback_summary.json", summary)
        return summary


def _rollback_one(folder):
    journal = _Journal(folder)
    results = {}
    for name, entry in journal.items():
        if entry["status"] == "rolled_back":
            continue
        try:
            frappe.db.begin()
            rows = frappe.db.sql(
                "select * from `tabSales Invoice` where name=%s for update", (name,), as_dict=True,
            )
            if not rows:
                raise ValueError("Invoice missing")
            current = _snapshot(rows[0])
            expected = dict(entry["snapshot"], place_of_supply=entry["new"])
            if current == entry["snapshot"]:
                results[name] = "Already original"
            elif current == expected:
                frappe.db.set_value("Sales Invoice", name, "place_of_supply", entry["old"], update_modified=False)
                results[name] = "Restored"
            else:
                raise ValueError("Invoice changed after repair; manual review required")
            frappe.db.commit()
            entry["status"] = "rolled_back"
            entry["rollback_time"] = _now()
            journal[name] = entry
            journal.save(name)
        except Exception as exc:
            frappe.db.rollback()
            results[name] = "Error: " + str(exc)
    _write(folder / "rollback_results.json", {"time": _now(), "results": results})
    return {"results_file": str(folder / "rollback_results.json"),
            "restored": sum(v == "Restored" for v in results.values()),
            "errors": sum(v.startswith("Error:") for v in results.values())}

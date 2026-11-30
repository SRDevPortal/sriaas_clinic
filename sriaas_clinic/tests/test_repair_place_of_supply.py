"""Database-free regression tests for the manual invoice repair."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sriaas_clinic.patches import repair_place_of_supply as repair


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.doc = dict(place_of_supply=None, gst_category="Unregistered",
                        address_display="Road<br>Odisha, State Code: 21<br>India",
                        shipping_address="Road<br>Uttar Pradesh, State Code: 09<br>India")
        self.address = dict(country="India", gst_state="Odisha", gst_state_number="21")

    def proposal(self):
        return repair._proposal(self.doc, self.address, "Billing Address", {"21-Odisha"})

    def test_matching_saved_address(self):
        self.assertEqual(self.proposal()[0], "21-Odisha")

    def test_changed_address_is_rejected(self):
        self.doc["address_display"] = "Tamil Nadu, State Code: 33"
        self.assertIsNone(self.proposal()[0])

    def test_shipping_basis_uses_shipping_snapshot(self):
        self.assertIsNone(repair._proposal(self.doc, self.address, "Shipping Address", {"21-Odisha"})[0])

    def test_special_cases_and_existing_values_are_rejected(self):
        for key, value in [("is_return", 1), ("gst_category", "Overseas"),
                           ("is_opening", "Yes"), ("place_of_supply", "09-Uttar Pradesh")]:
            with self.subTest(key=key):
                doc = dict(self.doc, **{key: value})
                self.assertIsNone(repair._proposal(doc, self.address, "Billing Address", {"21-Odisha"})[0])

    def test_missing_or_invalid_evidence(self):
        for saved in ["", "Odisha", "Odisha, State Code: 21<br>Odisha, State Code: 21"]:
            self.doc["address_display"] = saved
            self.assertIsNone(self.proposal()[0])
        self.address["gst_state_number"] = "09"
        self.assertIsNone(self.proposal()[0])


class FakeDB:
    def __init__(self, invoice, address):
        self.invoice = invoice
        self.address = address
        self.writes = []
        self.saved = None

    def begin(self):
        self.saved = self.invoice.copy()

    def sql(self, *args, **kwargs):
        return [self.invoice.copy()]

    def get_value(self, doctype, name, fields, **kwargs):
        return self.address.copy() if doctype == "Address" else self.invoice[fields]

    def set_value(self, doctype, name, field, value, **kwargs):
        self.writes.append((field, value, kwargs))
        self.invoice[field] = value

    def commit(self):
        self.saved = self.invoice.copy()

    def rollback(self):
        if self.saved is not None:
            self.invoice = self.saved.copy()


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.invoice = dict(name="INV-1", company="Company", docstatus=1, modified="original",
                            place_of_supply=None, company_gstin=None, customer_address="ADDR")
        self.address = dict(country="India", gst_state="Odisha", gst_state_number="21", modified="old")
        self.db = FakeDB(self.invoice, self.address)
        self.manifest = dict(site="test", records={"INV-1": {
            "snapshot": repair._snapshot(self.invoice), "proposed": "21-Odisha",
            "address": "ADDR", "address_snapshot": self.address.copy(),
        }})
        self.write_csv()
        for context in [
            patch.object(repair, "_folder", return_value=self.folder),
            patch.object(repair, "_load", return_value=self.manifest),
            patch.object(repair, "_backup", return_value="/backup.sql.gz"),
            patch.object(repair, "frappe", SimpleNamespace(db=self.db, session=SimpleNamespace(user="Administrator"))),
        ]:
            context.start()
            self.addCleanup(context.stop)

    def write_csv(self, approved="yes", proposed="21-Odisha"):
        with (self.folder / "review.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["invoice", "approved", "proposed"])
            writer.writeheader()
            writer.writerow(dict(invoice="INV-1", approved=approved, proposed=proposed))

    def test_apply_is_narrow_and_repeatable_then_rollback(self):
        self.assertEqual(repair.apply("run", "backup")["applied"], 1)
        self.assertEqual(self.db.writes, [("place_of_supply", "21-Odisha", {"update_modified": False})])
        self.assertIsNone(self.db.invoice["company_gstin"])
        self.assertEqual(repair.apply("run", "backup")["applied"], 0)
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])
        self.assertEqual(repair.apply("run", "backup")["applied"], 0)

    def test_unapproved_rows_are_not_written(self):
        self.write_csv(approved="no")
        self.assertEqual(repair.apply("run", "backup")["applied"], 0)
        self.assertEqual(self.db.writes, [])

    def test_changed_invoice_or_address_is_not_written(self):
        self.db.invoice["modified"] = "later"
        self.assertEqual(repair.apply("run", "backup")["applied"], 0)
        self.db.invoice["modified"] = "original"
        self.db.address["modified"] = "later"
        self.assertEqual(repair.apply("run", "backup")["applied"], 0)
        self.assertEqual(self.db.writes, [])

    def test_edited_proposal_is_rejected(self):
        self.write_csv(proposed="09-Uttar Pradesh")
        with self.assertRaises(ValueError):
            repair.apply("run", "backup")

    def test_rollback_refuses_later_edit(self):
        repair.apply("run", "backup")
        self.db.invoice["modified"] = "later"
        repair.rollback("run")
        self.assertEqual(self.db.invoice["place_of_supply"], "21-Odisha")

    def test_pending_journal_after_commit_can_be_rolled_back(self):
        repair.apply("run", "backup")
        journal = repair._Journal(self.folder)
        entry = journal.get("INV-1")
        entry["status"] = "pending"
        journal["INV-1"] = entry
        journal.save("INV-1")
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])

    def test_failed_write_does_not_commit(self):
        with patch.object(self.db, "set_value", side_effect=RuntimeError("write failed")):
            self.assertEqual(repair.apply("run", "backup")["applied"], 0)
        self.assertIsNone(self.db.invoice["place_of_supply"])
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])

    def test_apply_without_external_backup_creates_targeted_backup_first(self):
        original = self.db.set_value

        def checked_write(*args, **kwargs):
            backup = json.loads((self.folder / "targeted_backup.json").read_text())
            self.assertEqual(backup["records"]["INV-1"]["snapshot"]["place_of_supply"], None)
            return original(*args, **kwargs)

        with patch.object(self.db, "set_value", side_effect=checked_write):
            self.assertEqual(repair.apply("run")["applied"], 1)
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])

    def test_backup_failure_prevents_any_invoice_write(self):
        with patch.object(repair, "_targeted_backup", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                repair.apply("run")
        self.assertEqual(self.db.writes, [])

    def test_mismatched_backup_prevents_any_invoice_write(self):
        repair._write(self.folder / "targeted_backup.json", {"wrong": "backup"})
        with self.assertRaises(ValueError):
            repair.apply("run")
        self.assertEqual(self.db.writes, [])

    def test_automatic_apply_needs_no_csv_and_skips_ineligible_rows(self):
        (self.folder / "review.csv").unlink()
        self.manifest["records"]["INV-2"] = {"proposed": None}
        result = repair._apply("run", automatic=True)
        self.assertEqual(result["applied"], 1)
        self.assertEqual(self.db.invoice["place_of_supply"], "21-Odisha")
        journal = repair._Journal(self.folder)
        self.assertEqual(journal.get("INV-1")["mode"], "automatic")
        self.assertFalse((self.folder / "journal.json").exists())
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])

    def test_automatic_apply_does_not_overwrite_newly_populated_value(self):
        self.db.invoice["place_of_supply"] = "09-Uttar Pradesh"
        result = repair._apply("run", automatic=True)
        self.assertEqual(result["applied"], 0)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(self.db.invoice["place_of_supply"], "09-Uttar Pradesh")

    def test_automatic_apply_with_no_eligible_rows(self):
        self.manifest["records"] = {}
        result = repair._apply("run", automatic=True)
        self.assertEqual(result["applied"], 0)
        self.assertEqual(result["errors"], 0)
        self.assertEqual(self.db.writes, [])

    def test_existing_legacy_journal_can_be_rolled_back(self):
        repair.apply("run")
        entry = repair._Journal(self.folder).get("INV-1")
        repair._write(self.folder / "journal.json", {"INV-1": entry})
        repair.rollback("run")
        self.assertIsNone(self.db.invoice["place_of_supply"])


class AutoBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        from frappe import _dict
        self.docs = {
            f"INV-{i}": _dict(
                name=f"INV-{i}", company="Company", docstatus=1, modified="original",
                place_of_supply=None, company_gstin=None, customer_address="ADDR",
                gst_category="Unregistered", is_return=0, is_opening="No",
                posting_date="2026-11-17",
                address_display="Road<br>Odisha, State Code: 21<br>India",
            ) for i in range(7)
        }
        # Leave one ambiguous record blank; it must not be revisited in later pages.
        self.docs["INV-2"].address_display = "Tamil Nadu, State Code: 33"
        self.address = dict(country="India", gst_state="Odisha", gst_state_number="21", modified="old")
        self.queries = []
        self.selected = None

        def get_all(doctype, filters, fields, order_by, limit_page_length):
            self.queries.append((filters, limit_page_length))
            records = [d for d in self.docs.values() if not d.place_of_supply]
            if isinstance(filters, list):
                for field, op, value in filters:
                    if field == "name":
                        records = [d for d in records if (d.name > value if op == ">" else d.name <= value)]
            records.sort(key=lambda d: d.name, reverse=order_by == "name desc")
            return records[:limit_page_length]

        def get_value(doctype, name, fields, **kwargs):
            if doctype == "Company":
                return "India"
            if doctype == "Address":
                return self.address.copy()
            return self.docs[name][fields]

        def sql(query, args, **kwargs):
            return [dict(self.docs[args[0]])]

        def set_value(doctype, name, field, value, **kwargs):
            self.docs[name][field] = value

        fake = SimpleNamespace(
            db=SimpleNamespace(get_value=get_value, sql=sql, set_value=set_value,
                               begin=lambda: None, commit=lambda: None, rollback=lambda: None),
            get_all=get_all, local=SimpleNamespace(site="test"),
            session=SimpleNamespace(user="Administrator"),
            get_site_path=lambda *parts: str(self.folder.joinpath(*parts)),
        )
        context = patch.object(repair, "frappe", fake)
        context.start()
        self.addCleanup(context.stop)

    def test_shrinking_result_set_does_not_skip_invoices_and_parent_rollback(self):
        result = repair.auto_fix("Company", "Billing Address", batch_size=2)
        self.assertEqual(result["total"], 7)
        self.assertEqual(result["applied"], 6)
        self.assertEqual(result["ineligible"], 1)
        self.assertEqual(result["batches"], 4)
        self.assertEqual(result["errors"], 0)
        self.assertTrue(all(limit <= 2 for _, limit in self.queries))
        self.assertIsNone(self.docs["INV-2"].place_of_supply)
        for name, doc in self.docs.items():
            if name != "INV-2":
                self.assertEqual(doc.place_of_supply, "21-Odisha")
        parent = repair._folder(result["run_id"])
        children = json.loads((parent / "batches.json").read_text())
        self.assertEqual(len(children), 4)
        for child in children:
            folder = repair._folder(child)
            self.assertTrue((folder / "targeted_backup.json").exists())
            self.assertLessEqual(len(list((folder / "journal").glob("*.json"))), 2)
        restored = repair.rollback(result["run_id"])
        self.assertEqual(restored["restored"], 6)
        self.assertEqual(restored["errors"], 0)
        self.assertTrue(all(d.place_of_supply is None for d in self.docs.values()))

    def test_repeat_run_only_visits_remaining_missing_rows(self):
        repair.auto_fix("Company", "Billing Address", batch_size=2)
        result = repair.auto_fix("Company", "Billing Address", batch_size=2)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["applied"], 0)
        self.assertEqual(result["skipped"], 1)

    def test_no_missing_records(self):
        for doc in self.docs.values():
            doc.place_of_supply = "21-Odisha"
        result = repair.auto_fix("Company", "Billing Address", batch_size=2)
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["applied"], 0)
        self.assertEqual(result["batches"], 0)

    def test_invalid_batch_sizes(self):
        for size in (0, -1, 1001, 1.5, True, "invalid"):
            with self.subTest(size=size), self.assertRaises(ValueError):
                repair.auto_fix("Company", "Billing Address", batch_size=size)


if __name__ == "__main__":
    unittest.main()

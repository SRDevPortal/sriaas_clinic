from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from sriaas_clinic.api.encounter_flow import handlers


class EncounterBillingTests(TestCase):
    def test_reads_customer_and_display_name_together(self):
        doc = frappe._dict(patient="PAT", company="Clinic")
        with patch.object(frappe, "db", MagicMock()) as db, patch.object(handlers, "_ensure_customer") as create:
            db.get_value.return_value = {"customer": "CUST", "patient_name": "Example"}
            self.assertEqual(handlers._billing_customer_and_name(doc), ("CUST", "Example"))
            db.get_value.assert_called_once_with("Patient", "PAT", ["customer", "patient_name"], as_dict=True)
            create.assert_not_called()
            db.get_value.return_value = {"customer": None, "patient_name": "Example"}
            create.return_value = "NEW"
            self.assertEqual(handlers._billing_customer_and_name(doc), ("NEW", "Example"))
            create.assert_called_once_with("Example", "Clinic")

    def test_payment_uses_insert_validation_once(self):
        doc = frappe._dict(patient="PAT", company="Clinic")
        payment = MagicMock()
        payment.name = "PAY"
        payment.insert.side_effect = lambda **kw: payment.set_missing_values()
        with (
            patch.object(frappe, "db", MagicMock()),
            patch.object(frappe, "new_doc", return_value=payment),
            patch.object(frappe, "get_meta", return_value=MagicMock()),
            patch.object(handlers, "nowdate", return_value="2026-12-24"),
            patch.object(handlers, "_party_account", return_value="Receivable"),
            patch.object(handlers, "_mop_account", return_value="Cash"),
        ):
            result = handlers._create_draft_payment_entry(
                doc, "CUST", "Cash", 200, "INV", billing_name="Example"
            )
        self.assertEqual(result, "PAY")
        payment.insert.assert_called_once_with(ignore_permissions=True)
        payment.set_missing_values.assert_called_once_with()
        self.assertEqual(payment.update.call_args.args[0]["party_name"], "Example")
        self.assertEqual(payment.paid_from, "Receivable")
        self.assertEqual(payment.paid_to, "Cash")
        self.assertEqual(payment.intended_sales_invoice, "INV")

    def test_single_draft_lookup_includes_legacy_and_structured_links(self):
        with patch.object(frappe, "get_meta") as meta, patch.object(frappe, "db", MagicMock()) as db:
            db.sql.return_value = [("INV",)]
            for present in (False, True):
                meta.return_value.has_field.return_value = present
                self.assertTrue(handlers._has_encounter_invoice("ENC.1"))
                query, params = db.sql.call_args.args
                self.assertIn("docstatus = 0", query)
                self.assertEqual("source_encounter" in query, present)
                self.assertIn("remarks REGEXP", query)
                self.assertNotIn("ENC.1", query)
                self.assertIn(r"ENC\.1", params["pattern"])
            self.assertEqual(db.sql.call_count, 2)

    def test_legacy_marker_requires_complete_identifier(self):
        import re
        with patch.object(frappe, "get_meta"), patch.object(frappe, "db", MagicMock()) as db:
            db.sql.return_value = []
            self.assertFalse(handlers._has_encounter_invoice("ENC-1"))
            pattern = db.sql.call_args.args[1]["pattern"].replace("[:alnum:]", "a-zA-Z0-9")
            for suffix in ("1", "-A", "_2"):
                self.assertIsNone(re.search(pattern, "Patient Encounter: ENC-1" + suffix))
            self.assertTrue(re.search(pattern, "Created from Patient Encounter: ENC-1"))

    def test_repeated_invoice_rows_reuse_warehouse_and_stock_checks(self):
        rows = [frappe._dict(item_code="SKU", warehouse="WH") for _ in range(10)]
        with patch.object(handlers, "_valid_warehouse", return_value=True) as valid, \
             patch.object(handlers, "_is_stock_item", return_value=True) as stock:
            handlers._sanitize_si_warehouses(MagicMock(items=rows), "Clinic")
            valid.assert_called_once_with("WH", "Clinic")
            stock.assert_called_once_with("SKU")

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

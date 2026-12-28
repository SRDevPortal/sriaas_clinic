from contextlib import ExitStack
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from sriaas_clinic.api.encounter_flow import handlers
from sriaas_clinic.patches.v15_0 import add_encounter_invoice_index as migration


class BillingTransactionTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.doc = frappe._dict(
            docstatus=1, name="TEST-ENC", patient="TEST", company="Clinic",
            sr_encounter_type="Order", sr_encounter_place="OPD",
            sr_pe_order_items=[frappe._dict(sr_item_code="SKU", sr_item_name="Test",
                                            sr_item_qty=1, sr_item_rate=100)],
            enc_multi_payments=[frappe._dict(name=str(i), mmp_mode_of_payment="Cash",
                                            mmp_paid_amount=50) for i in (1, 2)],
            db_set=MagicMock(),
        )
        self.si = MagicMock()
        self.si.name = "INV"
        self.si.items = []
        self.si.append.side_effect = lambda field, row: self.si.items.append(frappe._dict(row))
        self.db = stack.enter_context(patch.object(frappe, "db", MagicMock()))
        self.db.sql.return_value = []
        self.db.get_value.return_value = "2026-12-28"
        self.rows = stack.enter_context(patch.object(frappe, "get_all", return_value=[
            frappe._dict(name=str(n), mmp_payment_entry=f"PE-{n}") for n in (1, 2)
        ]))
        self.alert = stack.enter_context(patch.object(frappe, "msgprint"))
        stack.enter_context(patch.object(frappe, "throw", side_effect=frappe.ValidationError("invalid")))
        stack.enter_context(patch.object(frappe, "get_meta"))
        stack.enter_context(patch.object(frappe, "new_doc", return_value=self.si))
        stack.enter_context(patch.object(frappe, "get_installed_apps", return_value=["payment_orchestrator"]))
        self.sync = MagicMock(side_effect=lambda **kwargs: kwargs)
        stack.enter_context(patch.object(frappe, "get_attr", return_value=self.sync))
        stack.enter_context(patch("sriaas_clinic.api.billing_address.set_encounter_invoice_address"))
        for name, result in dict(
            _billing_customer_and_name=("CUST", "Test"), nowdate="2026-12-28",
            _get_company_primary_address=None, _resolve_encounter_warehouse="WH",
            _valid_warehouse=True, _get_item_selling_rate=100, _is_non_kit_item=False,
            _set_tax_template_by_state=None, _apply_company_tax_template=None,
            _company_safe_tax_rows=None, _is_stock_item=True,
        ).items():
            stack.enter_context(patch.object(handlers, name, return_value=result))
        self.pay = stack.enter_context(patch.object(
            handlers, "_create_draft_payment_entry", side_effect=["PE-1", "PE-2"]
        ))

    def submit(self):
        try:
            handlers.create_billing_on_submit(self.doc, "on_submit")
        finally:
            self.db.commit.assert_not_called()
            self.db.rollback.assert_not_called()

    def test_two_payments_link_and_retry_does_not_create_more(self):
        self.doc.enc_multi_payments[0].mmp_payment_intent = "PI"
        self.submit()
        self.assertEqual(self.doc.enc_multi_payments[1].mmp_payment_entry, "PE-2")
        self.sync.assert_called_once_with(payment_intent="PI", sales_invoice="INV",
                                          payment_entry="PE-1", allocated_amount=50)
        self.db.sql.return_value = [("INV",)]
        self.submit()
        self.si.insert.assert_called_once()
        self.assertEqual(self.pay.call_count, 2)

    def test_second_payment_failure_aborts(self):
        self.pay.side_effect = ["PE-1", RuntimeError("payment failure")]
        with self.assertRaisesRegex(RuntimeError, "payment failure"):
            self.submit()
        self.doc.db_set.assert_not_called()
        self.alert.assert_not_called()

    def test_missing_child_update_aborts(self):
        self.rows.return_value = self.rows.return_value[:1]
        with self.assertRaises(frappe.ValidationError):
            self.submit()
        self.alert.assert_not_called()

    def test_encounter_link_failure_propagates(self):
        self.doc.db_set.side_effect = RuntimeError("link failure")
        with self.assertRaisesRegex(RuntimeError, "link failure"):
            self.submit()
        self.alert.assert_not_called()

    def test_missing_intent_aborts(self):
        self.doc.enc_multi_payments[0].mmp_payment_intent = "MISSING"
        self.sync.side_effect = None
        self.sync.return_value = None
        with self.assertRaises(frappe.ValidationError):
            self.submit()

    def test_failed_orchestrator_aborts(self):
        self.doc.enc_multi_payments[0].mmp_payment_intent = "PI"
        self.sync.side_effect = RuntimeError("allocation failed")
        with self.assertRaisesRegex(RuntimeError, "allocation failed"):
            self.submit()

    def test_previous_partial_invoice_requires_review(self):
        self.db.sql.return_value = [("INV",)]
        with self.assertRaises(frappe.ValidationError):
            self.submit()
        self.si.insert.assert_not_called()
        self.pay.assert_not_called()

    def test_appointment_without_items_cannot_drop_payment(self):
        self.doc.sr_encounter_type = "Appointment"
        self.doc.sr_pe_order_items = []
        with self.assertRaises(frappe.ValidationError):
            self.submit()
        self.doc.enc_multi_payments = []
        self.submit()
        self.si.insert.assert_not_called()

    def test_no_advance_still_creates_invoice_only(self):
        self.doc.enc_multi_payments = []
        self.submit()
        self.si.insert.assert_called_once()
        self.pay.assert_not_called()
        self.rows.assert_not_called()


class InvoiceIndexTests(TestCase):
    def test_equivalent_prefix_and_missing_link_skip_ddl(self):
        with patch.object(frappe, "db", MagicMock(db_type="mariadb")) as db:
            db.sql.return_value = [("existing", "docstatus,source_encounter")]
            migration.execute()
            db.has_column.return_value = False
            db.sql.return_value = []
            migration.execute()
            db.sql_ddl.assert_not_called()

    def test_conflicting_name_stops_migration(self):
        with patch.object(frappe, "db", MagicMock(db_type="mariadb")) as db:
            db.sql.return_value = [(migration.INDEX, "patient,docstatus")]
            with self.assertRaises(RuntimeError):
                migration.execute()
            db.sql_ddl.assert_not_called()

from unittest import TestCase
from unittest.mock import patch

from sriaas_clinic.api.encounter_flow.payment_guard import validate_billing_payments


class PaymentGuardTests(TestCase):
    def validate(self, rows):
        with patch("sriaas_clinic.api.encounter_flow.payment_guard.frappe.throw",
                   side_effect=ValueError):
            validate_billing_payments(rows)

    def test_same_transaction_with_different_intents_is_rejected(self):
        rows = [dict(mmp_paid_amount=1, mmp_payment_intent=i,
                     mmp_provider_payment_id="pay_1", mmp_gateway="Razorpay")
                for i in ("PI-1", "PI-2")]
        with self.assertRaises(ValueError):
            self.validate(rows)

    def test_same_intent_is_rejected(self):
        row = dict(mmp_paid_amount=1, mmp_payment_intent="PI-1")
        with self.assertRaises(ValueError):
            self.validate([row, row.copy()])

    def test_distinct_transactions_and_manual_rows_are_allowed(self):
        self.validate([
            dict(mmp_paid_amount=1, mmp_payment_intent="PI-1", mmp_provider_payment_id="pay_1"),
            dict(mmp_paid_amount=1, mmp_payment_intent="PI-2", mmp_provider_payment_id="pay_2"),
            dict(mmp_paid_amount=1, mmp_reference_no="cash"),
            dict(mmp_paid_amount=1, mmp_reference_no="cash"),
        ])

    def test_existing_payment_link_blocks_new_billing(self):
        with self.assertRaises(ValueError):
            self.validate([dict(mmp_paid_amount=1, mmp_payment_entry="PE-1")])

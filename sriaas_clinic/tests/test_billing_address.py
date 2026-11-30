import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

from frappe import _dict
from sriaas_clinic import hooks
from sriaas_clinic.api import billing_address as policy


class BillingAddressTests(unittest.TestCase):
    def setUp(self):
        self.addresses = {
            "A": _dict(name="A", address_line1="Road", city="Delhi", country="India",
                       disabled=0, is_your_company_address=0,
                       links=[_dict(link_doctype="Customer", link_name="C")])
        }
        self.customer = "C"
        self.primary = "A"
        def get_value(dt, name, field):
            return self.customer if dt == "Patient" else self.primary
        def get_all(dt, **kwargs):
            if dt == "Dynamic Link":
                return list(self.addresses)
            return [_dict(name=name) for name in self.addresses]
        def throw(message, **kwargs):
            raise ValueError(message)
        fake = SimpleNamespace(
            db=SimpleNamespace(get_value=get_value, exists=lambda dt, name: name in self.addresses),
            get_doc=lambda dt, name: self.addresses[name], get_all=get_all,
            throw=throw, bold=lambda x: x,
        )
        ctx = patch.object(policy, "frappe", fake)
        ctx.start()
        self.addCleanup(ctx.stop)
        ctx = patch.object(policy, "_", lambda x: x)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.si = _dict(customer="C", patient="P", customer_address="A")
        self.encounter = _dict(patient="P", sr_encounter_type="Order",
                               sr_pe_order_items=[_dict(item_code="ITEM")], flags=_dict())

    def test_invoice_requires_selected_address(self):
        self.si.customer_address = None
        with self.assertRaises(ValueError):
            policy.validate_sales_invoice(self.si)

    def test_valid_customer_address_and_returns(self):
        policy.validate_sales_invoice(self.si)
        self.si.is_return = 1
        policy.validate_sales_invoice(self.si)

    def test_disabled_company_unrelated_and_incomplete_addresses_are_rejected(self):
        original = dict(self.addresses["A"])
        cases = [
            {"disabled": 1}, {"is_your_company_address": 1},
            {"links": [_dict(link_doctype="Company", link_name="Company")]},
            {"links": [_dict(link_doctype="Customer", link_name="OTHER")]},
            {"city": ""}, {"address_line1": ""}, {"country": ""},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                self.addresses["A"] = _dict(original, **changes)
                with self.assertRaises(ValueError):
                    policy.validate_sales_invoice(self.si)

    def test_patient_only_address_requires_exact_patient_customer_relationship(self):
        self.addresses["A"].links = [_dict(link_doctype="Patient", link_name="P")]
        policy.validate_sales_invoice(self.si)
        self.si.patient = "Different Patient"
        with self.assertRaises(ValueError):
            policy.validate_sales_invoice(self.si)
        self.si.patient = "P"
        self.customer = "OTHER"
        with self.assertRaises(ValueError):
            policy.validate_sales_invoice(self.si)

    def test_encounter_conditions(self):
        for kind in ("Order", "Appointment", "order"):
            self.encounter.sr_encounter_type = kind
            with patch.object(policy, "resolve_encounter_address", return_value=("C", "A")) as resolve:
                policy.validate_encounter(self.encounter)
                resolve.assert_called_once()
        for kind, rows in (("Followup", [{}]), ("Order", []), ("Appointment", []), ("", [{}])):
            self.encounter.sr_encounter_type, self.encounter.sr_pe_order_items = kind, rows
            with patch.object(policy, "resolve_encounter_address") as resolve:
                policy.validate_encounter(self.encounter)
                resolve.assert_not_called()

    def test_encounter_missing_address_blocks(self):
        self.addresses.clear()
        with self.assertRaises(ValueError):
            policy.validate_encounter(self.encounter)

    def test_missing_customer_does_not_match_display_names(self):
        self.customer = None
        with self.assertRaisesRegex(ValueError, "link Patient"):
            policy.validate_encounter(self.encounter)

    def test_patient_address_resolution_and_invoice_assignment(self):
        self.primary = None
        self.addresses["A"].links = [_dict(link_doctype="Patient", link_name="P")]
        policy.validate_encounter(self.encounter)
        self.si.customer_address = None
        policy.set_encounter_invoice_address(self.encounter, self.si)
        self.assertEqual(self.si.customer_address, "A")

    def test_address_or_customer_changed_after_validation_is_rejected(self):
        policy.validate_encounter(self.encounter)
        self.addresses["A"].disabled = 1
        with self.assertRaises(ValueError):
            policy.set_encounter_invoice_address(self.encounter, self.si)
        self.addresses["A"].disabled = 0
        self.customer = "OTHER"
        with self.assertRaises(ValueError):
            policy.set_encounter_invoice_address(self.encounter, self.si)

    def test_hooks_only_block_submission_not_draft_save(self):
        for dt, function in [
            ("Sales Invoice", "validate_sales_invoice"),
            ("Patient Encounter", "validate_encounter"),
        ]:
            hook = "sriaas_clinic.api.billing_address." + function
            self.assertIn(hook, hooks.doc_events[dt]["before_submit"])
            for event in ("before_validate", "validate", "before_save"):
                self.assertNotIn(hook, hooks.doc_events[dt].get(event, []))
        source = (Path(__file__).parents[1] / "api/encounter_flow/handlers.py").read_text()
        start = source.index("def _create_billing_drafts_from_encounter")
        body = source[start:]
        self.assertLess(body.index("set_encounter_invoice_address(doc, si)"),
                        body.index("si.set_missing_values()"))


if __name__ == "__main__":
    unittest.main()

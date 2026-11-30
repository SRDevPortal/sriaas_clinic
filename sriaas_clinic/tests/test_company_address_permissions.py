import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sriaas_clinic import hooks
from sriaas_clinic.permissions import company_address as policy


class CompanyAddressPermissionsTests(unittest.TestCase):
    def setUp(self):
        self.db = SimpleNamespace(get_value=Mock(return_value=0), exists=Mock(return_value=False))
        def throw(message, exc):
            raise exc(message)
        fake = SimpleNamespace(db=self.db, session=SimpleNamespace(user="agent@example.com"),
                               throw=throw, PermissionError=PermissionError)
        context = patch.object(policy, "frappe", fake)
        context.start()
        self.addCleanup(context.stop)
        context = patch.object(policy, "_", lambda value: value)
        context.start()
        self.addCleanup(context.stop)
        self.doc = {"name": "Address-1", "is_your_company_address": 0,
                    "links": [{"link_doctype": "Customer", "link_name": "CUST-1"}]}

    def test_customer_address_keeps_standard_permissions(self):
        policy.guard(self.doc)
        self.assertIsNone(policy.has_permission(self.doc, "write"))

    def test_non_admin_cannot_check_company_flag(self):
        self.doc["is_your_company_address"] = 1
        with self.assertRaises(PermissionError):
            policy.guard(self.doc)

    def test_company_link_alone_is_protected(self):
        self.doc["links"] = [{"link_doctype": "Company", "link_name": "Company"}]
        with self.assertRaises(PermissionError):
            policy.guard(self.doc)

    def test_clearing_flag_does_not_bypass_stored_protection(self):
        self.db.get_value.return_value = 1
        with self.assertRaises(PermissionError):
            policy.guard(self.doc)

    def test_removing_company_link_does_not_bypass_stored_protection(self):
        self.db.exists.return_value = True
        with self.assertRaises(PermissionError):
            policy.guard(self.doc)
        self.assertEqual(self.db.exists.call_args.args[1]["parenttype"], "Address")

    def test_admin_is_the_only_exception_even_for_background_saves(self):
        self.doc["is_your_company_address"] = 1
        self.doc["flags"] = {"ignore_permissions": True}
        for user in ("system.manager@example.com", "Administrator@example.com", "Guest"):
            policy.frappe.session.user = user
            with self.subTest(user=user), self.assertRaises(PermissionError):
                policy.guard(self.doc)
        policy.frappe.session.user = "Administrator"
        policy.guard(self.doc)
        self.db.get_value.assert_not_called()

    def test_permission_uses_requested_user_and_does_not_block_read(self):
        self.doc["is_your_company_address"] = 1
        self.assertIsNone(policy.has_permission(self.doc, "write", user="Administrator"))
        for ptype in ("write", "create", "delete"):
            self.assertFalse(policy.has_permission(self.doc, ptype, user="manager@example.com"))
        self.assertIsNone(policy.has_permission(self.doc, "read"))

    def test_delete_and_rename_company_addresses_are_blocked(self):
        self.db.get_value.return_value = 1
        with self.assertRaises(PermissionError):
            policy.guard(self.doc, "on_trash")
        with self.assertRaises(PermissionError):
            policy.before_rename(self.doc, "before_rename", "Address-1", "New", False)

    def test_merging_customer_into_company_address_is_blocked(self):
        self.db.get_value.side_effect = lambda dt, name, field: int(name == "Company Address")
        with self.assertRaises(PermissionError):
            policy.before_rename(self.doc, "before_rename", "Address-1", "Company Address", True)

    def test_string_zero_does_not_protect_customer_address(self):
        self.doc["is_your_company_address"] = "0"
        policy.guard(self.doc)

    def test_hooks_registered_without_removing_existing_address_logic(self):
        events = hooks.doc_events["Address"]
        self.assertIn("sriaas_clinic.permissions.company_address.guard", events["before_validate"])
        self.assertEqual(events["before_save"][-1], "sriaas_clinic.permissions.company_address.guard")
        self.assertIn("sriaas_clinic.api.address.ensure_address_has_customer_link", events["before_save"])
        self.assertIn("before_rename", events)
        self.assertIn("on_trash", events)
        self.assertEqual(hooks.has_permission["Address"], "sriaas_clinic.permissions.company_address.has_permission")


if __name__ == "__main__":
    unittest.main()

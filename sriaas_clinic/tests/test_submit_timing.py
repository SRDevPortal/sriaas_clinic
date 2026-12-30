from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import CallbackManager

from sriaas_clinic.api.encounter_flow import submit_timing as timing


class SubmitTimingTests(TestCase):
    def setUp(self):
        self.doc = frappe._dict(flags=frappe._dict(), _action="submit", name="PRIVATE-ENC")
        self.callbacks = CallbackManager()
        self.request = frappe._dict(after_response=self.callbacks)

    def test_only_web_submit_opted_in(self):
        with patch.object(frappe, "conf", {}), patch.object(frappe, "local", frappe._dict(request=self.request)):
            timing.start(self.doc)
            frappe.conf["sr_profile_encounter_submit"] = 1
            self.doc._action = "save"
            timing.start(self.doc)
            self.doc._action = "submit"
            frappe.local.request = None
            timing.start(self.doc)
            self.assertFalse(self.doc.flags)

    def test_one_anonymous_report_after_response(self):
        with (
            patch.object(frappe, "conf", {"sr_profile_encounter_submit": 1}),
            patch.object(frappe, "local", frappe._dict(request=self.request)),
            patch.object(frappe, "logger", MagicMock()) as logger,
            patch.object(timing, "perf_counter", side_effect=[1, 1.01, 1.03, 1.04]),
        ):
            timing.start(self.doc)
            timing.start(self.doc)
            timing.validated(self.doc)
            timing.advance(self.doc, "invoice_lookup")
            logger.assert_not_called()
            self.callbacks.run()
            logger.return_value.info.assert_called_once()
            msg = logger.return_value.info.call_args.args[0]
            self.assertIn("validation_to_close_ms=40.0", msg)
            self.assertIn("document_and_hooks_ms=20.0", msg)
            self.assertIn("invoice_lookup_ms=10.0", msg)
            self.assertNotIn(self.doc.name, msg)

    def test_logging_error_does_not_interrupt_cleanup(self):
        with patch.object(frappe, "logger", side_effect=OSError):
            timing.SubmitTiming().report()

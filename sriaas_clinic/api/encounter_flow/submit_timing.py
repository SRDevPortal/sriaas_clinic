"""Optional web submit timings. Never retain the document or its identifiers in callbacks."""
import logging
from time import perf_counter

import frappe


class SubmitTiming:
    def __init__(self):
        self.start = self.last = perf_counter()
        self.stage = "validation"
        self.times = {}

    def advance(self, stage):
        now = perf_counter()
        self.times[self.stage] = round((now - self.last) * 1000, 2)
        self.last = now
        self.stage = stage

    def report(self):
        # Called after the response, including on validation/transaction errors.
        final_stage = self.stage
        self.advance("finished")
        elapsed = round((self.last - self.start) * 1000, 2)
        fields = " ".join(f"{key}_ms={value}" for key, value in self.times.items())
        try:
            logger = frappe.logger("encounter_submit_timing", allow_site=True)
            logger.setLevel(logging.INFO)
            logger.info(
                f"encounter_submit validation_to_close_ms={elapsed} last_stage={final_stage} {fields}"
            )
        except Exception:
            # A diagnostic log failure must not interfere with request cleanup.
            pass


def start(doc, method=None):
    if getattr(doc, "_action", None) != "submit" or frappe.conf.get("sr_profile_encounter_submit") != 1:
        return
    callbacks = getattr(getattr(frappe.local, "request", None), "after_response", None)
    if callbacks is None or doc.flags.get("sr_submit_timing"):
        return
    timing = SubmitTiming()
    doc.flags.sr_submit_timing = timing
    callbacks.add(timing.report)


def advance(doc, stage):
    timer = (getattr(doc, "flags", None) or {}).get("sr_submit_timing")
    if isinstance(timer, SubmitTiming):
        timer.advance(stage)


def validated(doc, method=None):
    advance(doc, "document_and_hooks")

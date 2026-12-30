from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from sriaas_clinic.maintenance import encounter_indexes as indexes


class EncounterIndexes(TestCase):
    def test_review_and_existing_index(self):
        db = MagicMock(db_type="mariadb")
        db.sql.side_effect = [
            [("sr_pe_id",), ("modified",)],
            [frappe._dict(Key_name="existing", Index_type="BTREE", Seq_in_index=i, Column_name=col)
             for i, col in enumerate(("sr_pe_id", "modified", "name"), 1)],
        ]
        with patch.object(frappe, "db", db):
            self.assertEqual(indexes.review(), {"id": "covered", "status": "missing_columns",
                                                "team": "missing_columns"})
            with self.assertRaises(ValueError):
                indexes.review(["id", "unknown"])
        self.assertEqual(db.sql.call_count, 2)

    def test_blocked_request_does_not_apply_a_partial_batch(self):
        db = MagicMock(db_type="mariadb")
        columns = [(col,) for _, fields in indexes.INDEXES.values() for col in fields]
        ignored = frappe._dict(Key_name=indexes.INDEXES["team"][0], Index_type="BTREE", Ignored="YES")
        for available, existing in [([("sr_pe_id",), ("modified",)], []), (columns, [ignored])]:
            db.reset_mock()
            db.sql.side_effect = [available, existing]
            with patch.object(frappe, "db", db), self.assertRaisesRegex(ValueError, "team"):
                indexes.review(["id", "team"])
            self.assertEqual(db.sql.call_count, 2)

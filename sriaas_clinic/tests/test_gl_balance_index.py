from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from sriaas_clinic.maintenance import gl_balance_index as balance


def index_rows(fields=balance.FIELDS, name=balance.INDEX):
    return [
        frappe._dict(Key_name=name, Column_name=field, Seq_in_index=n, Index_type="BTREE")
        for n, field in enumerate(fields, 1)
    ]


class BalanceIndexTests(TestCase):
    def setUp(self):
        self.db = MagicMock(db_type="mariadb")
        self.columns = [(field,) for field in balance.FIELDS]
        patched = patch.object(frappe, "db", self.db)
        patched.start()
        self.addCleanup(patched.stop)

    def test_plan_is_read_only_and_requires_an_explicit_boolean(self):
        self.db.sql.side_effect = [self.columns, index_rows(balance.FIELDS[:3], "narrow")]
        self.assertEqual(balance.review()["status"], "missing")
        for arg in ("false", "true", 1, None):
            with self.assertRaises(ValueError):
                balance.review(arg)
        self.db.db_type = "postgres"
        with self.assertRaises(ValueError):
            balance.review(True)
        self.db.sql_ddl.assert_not_called()

    def test_online_install_is_verified_and_idempotent(self):
        self.db.sql.side_effect = [self.columns, [], self.columns, index_rows(), self.columns, index_rows()]
        self.assertEqual(balance.review(True)["status"], "added")
        self.assertEqual(balance.review(True)["status"], "covered")
        self.db.sql_ddl.assert_called_once()
        ddl = self.db.sql_ddl.call_args.args[0]
        self.assertIn("WAIT 5", ddl)
        self.assertIn("ALGORITHM=INPLACE, LOCK=NONE", ddl)
        self.assertIn("`account`, `is_cancelled`, `posting_date`, `debit_in_account_currency`, `credit_in_account_currency`", ddl)

    def test_equivalent_covering_index_skips_creation(self):
        fields = ("is_cancelled", "account", "posting_date", "company",
                  "credit_in_account_currency", "debit_in_account_currency")
        self.db.sql.side_effect = [self.columns, index_rows(fields, "other")]
        self.assertEqual(balance.review(True), {"status": "covered", "index": "other"})
        self.db.sql_ddl.assert_not_called()

    def test_unusable_or_conflicting_index_blocks_ddl(self):
        for change in ({"Sub_part": 12}, {"Ignored": "YES"}, {"Column_name": "company"}, {"Index_type": "HASH"}):
            rows = index_rows()
            rows[0].update(change)
            self.db.sql.side_effect = [self.columns, rows]
            with self.assertRaises(RuntimeError):
                balance.review(True)
        self.db.sql.side_effect = [self.columns[:-1]]
        with self.assertRaises(RuntimeError):
            balance.review(True)
        self.db.sql_ddl.assert_not_called()

    def test_failed_verification_does_not_repeat_ddl(self):
        self.db.sql.side_effect = [self.columns, [], self.columns, []]
        with self.assertRaises(RuntimeError):
            balance.review(True)
        self.db.sql_ddl.assert_called_once()

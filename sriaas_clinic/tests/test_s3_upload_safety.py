import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from sriaas_clinic.api.s3 import client, file_hooks, upload


class UploadSafetyTests(TestCase):
    def test_upload_timeouts_are_scoped(self):
        with patch.object(client, "is_s3_enabled", return_value=True), patch.object(
            client.boto3, "client"
        ) as factory, patch.object(frappe, "conf", {}):
            client.get_s3_client()
            self.assertNotIn("config", factory.call_args.kwargs)
            client.get_s3_client(upload=True)
            config = factory.call_args.kwargs["config"]
            self.assertEqual((config.connect_timeout, config.read_timeout), (3, 15))
            self.assertEqual(config.retries["total_max_attempts"], 2)

    def test_size_check_before_switching_to_s3(self):
        doc = SimpleNamespace(file_name="a.pdf", name="TEST", file_url="/files/a.pdf",
            attached_to_doctype="Patient Encounter", attached_to_name="new-patient-encounter-test")
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(upload, "get_s3_client") as factory,
            patch.object(upload, "get_bucket", return_value="test"),
            patch.object(upload, "get_logger") as logger,
            patch.object(upload, "get_file_path", return_value=folder + "/a.pdf"),
            patch.object(upload, "_get_max_upload_bytes", return_value=100),
            patch.object(frappe, "conf", {"aws_s3_prefix": "test"}),
        ):
            Path(folder, "a.pdf").write_bytes(b"abc")
            head = factory.return_value.head_object
            head.return_value = {"ContentLength": 2}
            self.assertIsNone(upload.upload_file_to_s3(doc))
            logger.return_value.error.assert_called_with("S3_UPLOAD_SIZE_MISMATCH")
            head.return_value = {"ContentLength": 3}
            self.assertTrue(upload.upload_file_to_s3(doc))
            head.side_effect = TimeoutError()
            self.assertIsNone(upload.upload_file_to_s3(doc))
            self.assertTrue(Path(folder, "a.pdf").exists())

    def test_cleanup_respects_replaced_and_shared_files(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(frappe, "db", MagicMock()) as db:
            path = Path(folder, "a.pdf")
            for shared, replaced in [(True, False), (False, True), (False, False)]:
                db.exists.return_value = shared
                path.write_bytes(b"abc")
                file_hooks._cleanup_after_commit(path, "/files/a.pdf", path.stat())
                self.assertTrue(path.exists())
                if replaced:
                    path.write_bytes(b"changed")
                db.after_commit.add.call_args.args[0]()
                self.assertEqual(path.exists(), shared or replaced)

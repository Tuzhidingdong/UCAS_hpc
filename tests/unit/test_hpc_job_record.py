import importlib.util
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "scripts" / "hpc_job_record.py"
spec = importlib.util.spec_from_file_location("hpc_job_record", SCRIPT)
record = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record)


class JobRecordTests(unittest.TestCase):
    def make_record(self, state, exit_code, app_ok):
        return {
            "slurm": {"state": state, "exit_code": exit_code},
            "application": {"normal_termination": app_ok},
        }

    def test_pass_requires_scheduler_and_application_success(self):
        row = self.make_record("COMPLETED", "0:0", True)
        record.refresh_status(row)
        self.assertEqual(row["status"], "PASS")

    def test_scheduler_success_without_app_marker_is_not_pass(self):
        row = self.make_record("COMPLETED", "0:0", None)
        record.refresh_status(row)
        self.assertEqual(row["status"], "AWAITING_APPLICATION_CHECK")

    def test_failed_scheduler_state_is_fail(self):
        row = self.make_record("OUT_OF_MEMORY", "0:125", None)
        record.refresh_status(row)
        self.assertEqual(row["status"], "FAIL")

    def test_parsable_sacct_rows_and_memory_order(self):
        rows = record.parse_parsable_rows(
            "777|COMPLETED|00:00:10|0:0|node07|\\n", 5
        )
        self.assertEqual(rows[0][0], "777")
        self.assertEqual(rows[0][4], "node07")
        self.assertGreater(record.memory_sort_key("1G"), record.memory_sort_key("900M"))
        self.assertEqual(record.memory_sort_key("Unknown"), -1.0)

    def test_sync_updates_slurm_but_does_not_mark_application_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = record.target_path(root, "777")
            record.save(target, {
                "schema_version": 1, "job_id": "777",
                "slurm": {"state": "SUBMITTED", "exit_code": None},
                "application": {"normal_termination": None},
            })
            responses = [
                ("777|COMPLETED|00:00:10|0:0|node07|\\n", 5),
                ("777.batch|COMPLETED|50M|\\n777.0|COMPLETED|120M|\\n777.extern|COMPLETED|0|\\n", 3),
            ]
            with patch.object(record, "ssh_sacct", side_effect=responses):
                record.sync_record(SimpleNamespace(
                    project_root=temp, job_id="777", connection_alias="hpc"
                ))
            saved = record.load(target)
            self.assertEqual(saved["slurm"]["state"], "COMPLETED")
            self.assertEqual(saved["slurm"]["elapsed"], "00:00:10")
            self.assertEqual(saved["slurm"]["node_list"], "node07")
            self.assertEqual(saved["slurm"]["max_rss"], "120M")
            self.assertEqual(saved["slurm"]["max_rss_scope"], "per_task")
            self.assertEqual(saved["status"], "AWAITING_APPLICATION_CHECK")

    def test_job_record_path_is_inside_installed_skill(self):
        with tempfile.TemporaryDirectory() as temp:
            path = record.target_path(Path(temp), "778")
            self.assertIn(".agents", path.parts)
            self.assertIn("hpc-remote-workflow", path.parts)
            self.assertTrue(str(path).endswith("778.json"))

    def test_sacct_sync_parser_and_per_task_memory_order(self):
        rows = record.parse_parsable_rows(
            "777|COMPLETED|00:00:10|0:0|node07|\\n", 5
        )
        self.assertEqual(rows[0][0], "777")
        self.assertEqual(rows[0][4], "node07")
        self.assertGreater(record.memory_sort_key("1G"), record.memory_sort_key("900M"))
        self.assertEqual(record.memory_sort_key("Unknown"), -1.0)
        self.assertEqual(record.memory_sort_key("0"), 0.0)

    def test_sync_updates_scheduler_but_waits_for_application_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = record.target_path(root, "777")
            record.save(target, {
                "schema_version": 1, "job_id": "777",
                "slurm": {"state": "SUBMITTED", "exit_code": None},
                "application": {"normal_termination": None},
            })
            responses = [
                ("777|COMPLETED|00:00:10|0:0|node07|\\n", 5),
                ("777.batch|COMPLETED|50M|\\n777.0|COMPLETED|120M|\\n777.extern|COMPLETED|0|\\n", 3),
            ]
            with patch.object(record, "ssh_sacct", side_effect=responses):
                record.sync_record(SimpleNamespace(
                    project_root=temp, job_id="777", connection_alias="hpc"
                ))
            saved = record.load(target)
            self.assertEqual(saved["slurm"]["state"], "COMPLETED")
            self.assertEqual(saved["slurm"]["elapsed"], "00:00:10")
            self.assertEqual(saved["slurm"]["node_list"], "node07")
            self.assertEqual(saved["slurm"]["max_rss"], "120M")
            self.assertEqual(saved["slurm"]["max_rss_scope"], "per_task")
            self.assertEqual(saved["status"], "AWAITING_APPLICATION_CHECK")

    def test_job_record_path_matches_installed_skill_location(self):
        with tempfile.TemporaryDirectory() as temp:
            path = record.target_path(Path(temp), "778")
            self.assertIn(".agents", path.parts)
            self.assertIn("hpc-remote-workflow", path.parts)
            self.assertTrue(str(path).endswith("778.json"))

    def test_only_explicit_regular_files_are_hashed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "input.in"
            target.write_text("smoke", encoding="utf-8")
            info = record.file_info("input.in", root)
            self.assertEqual(info["size_bytes"], 5)
            self.assertEqual(len(info["sha256"]), 64)
            with self.assertRaises(ValueError):
                record.file_info(".", root)


if __name__ == "__main__":
    unittest.main()

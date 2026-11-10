import importlib.util
import tempfile
import unittest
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

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "scripts" / "hpc_job_record.py"
spec = importlib.util.spec_from_file_location("hpc_job_record_invocations", HELPER)
records = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(records)


class InvocationLedgerTests(unittest.TestCase):
    def sample(self):
        return {
            "invocation_ref": "pipeline:run:task:attempt-1",
            "idempotency_key": "a" * 64,
            "package_sha256": "b" * 64,
            "calculation_operation": "cp2k.energy",
            "state": "PREPARING",
            "status": "PREPARING",
            "remote": {"directory": "/sanitized/project/job"},
            "slurm": {"state": "UNKNOWN", "exit_code": None},
            "application": {"normal_termination": None},
            "inputs": [],
            "results": [],
        }

    def test_reservation_is_persisted_and_repeat_reuses_same_ledger_record(self):
        with tempfile.TemporaryDirectory() as temp:
            first_path, first, created = records.reserve_invocation(temp, self.sample())
            second_path, second, created_again = records.reserve_invocation(temp, self.sample())
            self.assertTrue(created)
            self.assertFalse(created_again)
            self.assertEqual(first_path, second_path)
            self.assertEqual(first["invocation_ref"], second["invocation_ref"])
            self.assertEqual(len(list(records.invocation_ledger_dir(temp).glob("*.json"))), 1)

    def test_idempotency_key_cannot_be_rebound_to_another_invocation(self):
        with tempfile.TemporaryDirectory() as temp:
            records.reserve_invocation(temp, self.sample())
            changed = self.sample()
            changed["invocation_ref"] = "different-invocation"
            with self.assertRaises(ValueError):
                records.reserve_invocation(temp, changed)

    def test_reservation_promotes_to_existing_numeric_job_record(self):
        with tempfile.TemporaryDirectory() as temp:
            records.reserve_invocation(temp, self.sample())
            target, record = records.bind_invocation_job(temp, self.sample()["invocation_ref"], "321")
            self.assertTrue(target.is_file())
            self.assertEqual(record["job_id"], "321")
            self.assertEqual(record["record_kind"], "callable_invocation")
            self.assertEqual(records.find_invocation(temp, idempotency_key="a" * 64)[1]["job_id"], "321")
            self.assertEqual(len(list(records.invocation_ledger_dir(temp).glob("*.json"))), 1)

    def test_reservation_rejects_package_digest_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            records.reserve_invocation(temp, self.sample())
            changed = self.sample()
            changed["package_sha256"] = "c" * 64
            with self.assertRaises(ValueError):
                records.reserve_invocation(temp, changed)


if __name__ == "__main__":
    unittest.main()

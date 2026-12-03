from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "scripts" / "ucas_hpc_cli.py"
spec = importlib.util.spec_from_file_location("ucas_hpc_cli", CLI_PATH)
cli = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(cli)


class UcasCallableContractTests(unittest.TestCase):
    def make_request(self, root: Path) -> dict:
        input_path = root / "input.inp"
        input_path.write_text("&GLOBAL\n  PROJECT demo\n&END GLOBAL\n", encoding="utf-8")
        script_path = root / "job.slurm"
        script_path.write_text(
            "#!/bin/bash\n#SBATCH --partition=node\n#SBATCH --nodes=1\n#SBATCH --ntasks=1\n"
            "#SBATCH --cpus-per-task=1\n#SBATCH --mem=4G\n#SBATCH --time=00:10:00\n"
            "set -e\necho UCAS_TEST\n",
            encoding="utf-8",
            newline="\n",
        )
        inputs = [{
            "artifact_ref": "artifact:input-1",
            "local_path": str(input_path),
            "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
        }]
        script = {
            "artifact_ref": "artifact:script-1",
            "local_path": str(script_path),
            "sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
        }
        calculation = {
            "operation": "cp2k-energy",
            "resource_profile": {
                "partition": "node", "nodes": 1, "ntasks": 1,
                "cpus_per_task": 1, "memory": "4G", "walltime": "00:10:00",
            },
        }
        package = {
            "inputs": inputs,
            "script": script,
            "selected_outputs": ["energy.out", "slurm.log"],
        }
        package["sha256"] = cli.package_digest(package, calculation)
        return {
            "contract_version": "1.0",
            "backend_id": "ucas_hpc",
            "operation": "preflight",
            "invocation_ref": "pipeline-run:task-17:attempt-1",
            "pipeline": {"task_ref": "task-17", "run_ref": "run-3"},
            "calculation": calculation,
            "package": package,
        }

    def test_capabilities_describe_supported_and_blocked_operations(self):
        response, code = cli.execute({
            "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "capabilities"
        })
        self.assertEqual(code, 0)
        self.assertEqual(response["state"], "READY")
        self.assertTrue(response["capabilities"]["status"]["supported"])
        self.assertFalse(response["capabilities"]["submit"]["supported"])
        self.assertFalse(response["capabilities"]["prepare"]["supported"])

    def test_preflight_validates_immutable_files_and_canonical_package_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertEqual(response["package_sha256"], request["package"]["sha256"])
            self.assertEqual(response["files_verified"], 2)
            self.assertEqual(len(response["input_digests"]), 1)

    def test_preflight_rejects_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            request["package"]["inputs"][0]["sha256"] = "0" * 64
            request["operation"] = "preflight"
            response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["state"], "BLOCKED")
            self.assertEqual(response["diagnostics"][0]["code"], "PREFLIGHT_VALIDATION_FAILED")

    def test_preflight_rejects_partial_or_unresolved_slurm_script(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            script_path = Path(request["package"]["script"]["local_path"])
            script_path.write_text("#!/bin/bash\necho @@MISSING@@\n", encoding="utf-8")
            request["package"]["script"]["sha256"] = hashlib.sha256(script_path.read_bytes()).hexdigest()
            request["package"]["sha256"] = cli.package_digest(request["package"], request["calculation"])
            response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertIn("SBATCH", response["diagnostics"][0]["message"])

    def test_preflight_never_contacts_remote_host(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            with patch.object(cli.subprocess, "run", return_value=CompletedProcess([], 0, "", "")) as run:
                response, code = cli.execute(request)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertFalse(any(
                call.args and isinstance(call.args[0], list)
                and call.args[0] and str(call.args[0][0]).lower() in {"ssh", "scp", "sbatch"}
                for call in run.call_args_list
            ))

    def test_submit_fails_closed_even_with_exact_digest_authorization(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            request["operation"] = "submit"
            request["authorization"] = {
                "reference": "owner-approval-123", "decision": "APPROVED",
                "operation": "submit", "package_sha256": request["package"]["sha256"],
            }
            with patch.object(cli.subprocess, "run") as run:
                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["state"], "BLOCKED")
            self.assertEqual(response["diagnostics"][0]["code"], "SAFE_SUBMISSION_NOT_IMPLEMENTED")
            self.assertFalse(any(
                call.args and isinstance(call.args[0], list)
                and "sbatch" in [str(x).lower() for x in call.args[0]]
                for call in run.call_args_list
            ))

    def test_repeated_submit_invocation_stays_blocked_without_remote_side_effects(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            request["operation"] = "submit"
            request["authorization"] = {
                "reference": "owner-approval-repeat", "decision": "APPROVED",
                "operation": "submit", "package_sha256": request["package"]["sha256"],
            }
            with patch.object(cli.subprocess, "run") as run:
                first, first_code = cli.execute(request)
                second, second_code = cli.execute(request)
            self.assertEqual(first_code, cli.EXIT_BLOCKED)
            self.assertEqual(second_code, cli.EXIT_BLOCKED)
            self.assertEqual(first["state"], "BLOCKED")
            self.assertEqual(second["state"], "BLOCKED")
            run.assert_not_called()

    def test_submit_rejects_missing_or_mismatched_authorization(self):
        request = {
            "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "submit",
            "package": {"sha256": "a" * 64},
        }
        response, code = cli.execute(request)
        self.assertEqual(code, cli.EXIT_BLOCKED)
        self.assertEqual(response["diagnostics"][0]["code"], "AUTHORIZATION_BINDING_INVALID")

    def test_reconcile_without_job_id_stays_unknown_and_never_resubmits(self):
        request = {
            "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "reconcile",
            "invocation_ref": "pipeline-run:task-17:attempt-1",
        }
        with patch.object(cli.subprocess, "run") as run:
            response, code = cli.execute(request)
        self.assertEqual(code, cli.EXIT_UNKNOWN)
        self.assertEqual(response["state"], "SUBMISSION_UNKNOWN")
        self.assertEqual(response["diagnostics"][0]["code"], "INVOCATION_LOOKUP_NOT_AVAILABLE")
        self.assertEqual(run.call_count, 0)

    def test_status_delegates_to_existing_job_record_helper_not_a_new_ledger(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = root / ".agents/skills/hpc-remote-workflow/.hpc/job-records"
            ledger.mkdir(parents=True)
            (ledger / "778.json").write_text(json.dumps({
                "schema_version": 1, "job_id": "778", "status": "AWAITING_APPLICATION_CHECK",
                "slurm": {"state": "COMPLETED", "elapsed": "00:01:12", "exit_code": "0:0"},
                "application": {"normal_termination": None},
            }), encoding="utf-8")
            request = {
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "status",
                "job": {"job_id": "778"},
                "runtime": {"project_root": str(root), "connection_alias": "hpc"},
            }
            commands = []

            def fake_run(command, **kwargs):
                commands.append(command)
                if "sync" in command:
                    return CompletedProcess(command, 0, "status=AWAITING_APPLICATION_CHECK\n", "")
                if "show" in command:
                    return CompletedProcess(command, 0, (ledger / "778.json").read_text(encoding="utf-8"), "")
                self.fail(f"Unexpected helper invocation: {command}")

            with patch.object(cli.subprocess, "run", side_effect=fake_run):
                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "AWAITING_VALIDATION")
            self.assertEqual(response["backend_job_ref"]["value"], "778")
            self.assertEqual(response["job_record_ref"], "ucas-hpc-job-record:778")
            self.assertEqual(response["input_digests"], [])
            self.assertEqual(response["diagnostics"][0]["code"], "LEGACY_RECORD_HAS_NO_PACKAGE_DIGEST")
            self.assertEqual(len(commands), 2)
            self.assertTrue(all(str(cli.record_helper()) in command for command in commands))
            self.assertFalse((ledger / "invocations").exists())
            self.assertEqual(sorted(p.name for p in ledger.iterdir()), ["778.json"])

    def test_confirmed_application_failure_maps_to_failed(self):
        record = {
            "status": "AWAITING_APPLICATION_CHECK",
            "slurm": {"state": "COMPLETED", "exit_code": "0:0"},
            "application": {"normal_termination": False},
        }
        self.assertEqual(cli.map_record_state(record), "FAILED")

    def test_status_rejects_unsafe_connection_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            request = {
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "status",
                "job": {"job_id": "778"},
                "runtime": {"project_root": temp, "connection_alias": "hpc;rm -rf /"},
            }
            with patch.object(cli.subprocess, "run") as run:
                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "JOB_REFERENCE_INVALID")
            run.assert_not_called()

    def test_response_does_not_echo_machine_local_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_request(Path(temp))
            request["pipeline"]["local_secret_path"] = "C:\\private\\do-not-return"
            response, _ = cli.execute(request)
            serialized = json.dumps(response)
            self.assertNotIn(str(temp), serialized)
            self.assertNotIn("local_secret_path", serialized)

    def test_main_emits_one_json_object_on_stdout(self):
        with tempfile.TemporaryDirectory() as temp:
            request_path = Path(temp) / "request.json"
            request_path.write_text(json.dumps({
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "capabilities"
            }), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["--request", str(request_path)])
            self.assertEqual(code, 0)
            parsed = json.loads(stdout.getvalue())
            self.assertEqual(parsed["operation"], "capabilities")
            self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()

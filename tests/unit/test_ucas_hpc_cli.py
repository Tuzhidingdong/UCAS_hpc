from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
    def write_project_config(self, root: Path) -> None:
        config = {
            "schema_version": 1,
            "connection_alias": "hpc",
            "slurm": {"account": "test-account"},
            "storage": {"remote_project_root": "/sanitized/ucas/projects"},
            "project": {"remote_directory": "/sanitized/ucas/projects/demo"},
            "software": {"preferred_modules": {"cp2k": "cp2k/2025.2-openmpi"}},
            "resource_profiles": {
                "cp2k-test": {
                    "software": "cp2k",
                    "template": "cp2k-2025.2-openmpi.slurm",
                    "partition": "node",
                    "nodes": 1,
                    "ntasks": 1,
                    "cpus_per_task": 1,
                    "memory": "4G",
                    "walltime": "00:10:00",
                    "account": "test-account",
                    "output_files": {
                        "cp2k_output": {"relative_path": "cp2k.out", "format_id": "cp2k-output"},
                        "slurm_stdout": {"relative_path": "slurm-%j.out", "format_id": "text"},
                    },
                },
                "ucas-cpu": {
                    "software": "cp2k",
                    "template": "cp2k-2025.2-openmpi.slurm",
                    "partition": "node",
                    "nodes": 1,
                    "ntasks": 1,
                    "cpus_per_task": 1,
                    "memory": "4G",
                    "walltime": "00:10:00",
                    "account": "test-account",
                }
            },
        }
        (Path(root) / "hpc-project.json").write_text(json.dumps(config), encoding="utf-8")

    def package_sha256(self, calculation: dict, package: dict) -> str:
        rows = []
        for item in package["inputs"] + package.get("dependencies", []):
            rows.append({
                "artifact_ref": item["artifact_ref"],
                "sha256": item["sha256"].lower(),
                "relative_path": item["relative_path"],
                "role": item["role"],
                "format_id": item.get("format_id"),
            })
        rows.sort(key=lambda row: (row["artifact_ref"], row["relative_path"]))
        manifest = {
            "calculation_operation": calculation["operation"],
            "resource_profile": calculation["resource_profile"],
            "inputs": rows,
            "selected_outputs": sorted(package["selected_outputs"], key=lambda row: (row["artifact_ref"], row["relative_path"])),
        }
        return hashlib.sha256(cli.canonical_json(manifest)).hexdigest()

    def make_request(self, root: Path, operation: str = "preflight") -> dict:
        self.write_project_config(root)
        input_path = root / "inputs" / "cp2k input.inp"
        input_path.parent.mkdir(parents=True, exist_ok=True)
        input_path.write_text("&GLOBAL\n  PROJECT demo\n&END GLOBAL\n", encoding="utf-8")
        input_row = {
            "artifact_ref": "artifact:primary",
            "local_path": str(input_path),
            "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
            "relative_path": "inputs/cp2k input.inp",
            "role": "primary_input",
            "format_id": "cp2k-input",
        }
        calculation = {"operation": "cp2k.energy", "resource_profile": "cp2k-test"}
        package = {
            "inputs": [input_row],
            "dependencies": [],
            "selected_outputs": [
                {"artifact_ref": "artifact:cp2k-output", "relative_path": "cp2k.out",
                 "role": "cp2k_output", "format_id": "cp2k-output"},
                {"artifact_ref": "artifact:slurm-stdout", "relative_path": "slurm-%j.out",
                 "role": "slurm_stdout", "format_id": "text"},
            ],
        }
        package["sha256"] = self.package_sha256(calculation, package)
        return {
            "contract_version": "1.0",
            "backend_id": "ucas_hpc",
            "operation": operation,
            "invocation_ref": "pipeline-run:task-17:attempt-1",
            "idempotency_key": "idem-task17-attempt1",
            "pipeline": {"task_ref": "task-17", "run_ref": "run-3"},
            "calculation": calculation,
            "package": package,
        }

    def local_settings(self, root: Path):
        return patch.object(cli, "local_connection_settings",
                            return_value=(root, "hpc", "cp2k/2025.2-openmpi"))

    def create_prepared_record(self, root: Path, request: dict, *, state: str = "PREPARED", job_id: str | None = None):
        with self.local_settings(root):
            audit = cli.validate_preflight(request)
        audit["alias"] = "hpc"
        remote_dir = "/sanitized/ucas/projects/demo/jobs/" + hashlib.sha256(
            request["idempotency_key"].encode()
        ).hexdigest()[:32]
        job_name = "ucas-" + hashlib.sha256(request["idempotency_key"].encode()).hexdigest()[:24]
        record = cli.record_for_preparation(
            root, audit, request, remote_dir, job_name, "c" * 64,
            audit["script_sha256"], len(audit["rendered_script"]),
        )
        record["state"] = state
        record["status"] = state
        record["slurm"]["state"] = "SUBMITTED" if state == "SUBMITTED" else "UNKNOWN"
        ledger = cli.ledger_api()
        path, record, _ = ledger.reserve_invocation(root, record)
        if job_id:
            _, record = ledger.update_invocation(root, request["invocation_ref"], {
                "job_id": job_id, "state": "SUBMITTED", "status": "SUBMITTED",
                "slurm": {**record["slurm"], "state": "SUBMITTED"},
            })
            _, record = ledger.bind_invocation_job(root, request["invocation_ref"], job_id)
        return record

    def test_capabilities_advertise_full_native_lifecycle(self):
        response, code = cli.execute({
            "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "capabilities"
        })
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(response["state"], "READY")
        self.assertTrue(response["capabilities"]["prepare"]["supported"])
        self.assertTrue(response["capabilities"]["submit"]["supported"])
        self.assertTrue(response["capabilities"]["collect"]["supported"])
        self.assertTrue(response["capabilities"]["reconcile"]["never_resubmits"])
        self.assertIn("validate_input", response["capabilities"]["supported_operations"])

    def test_preflight_renders_backend_owned_template_without_script_input_or_remote_calls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root)
            with self.local_settings(root):
                with patch.object(cli, "run_ssh") as ssh:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertEqual(response["package_sha256"], request["package"]["sha256"])
            self.assertEqual(response["resource_profile_id"], "cp2k-test")
            self.assertEqual(response["files_verified"], 1)
            self.assertRegex(response["script_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotIn("script", request["package"])
            ssh.assert_not_called()

    def test_preflight_rejects_input_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root)
            request["package"]["inputs"][0]["sha256"] = "0" * 64
            with self.local_settings(root):
                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "PREFLIGHT_VALIDATION_FAILED")

    def test_preflight_rejects_unknown_resource_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root)
            request["calculation"]["resource_profile"] = "pipeline-made-up-profile"
            with self.local_settings(root):
                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertIn("not defined", response["diagnostics"][0]["message"])

    def test_prepare_stages_only_declared_files_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "prepare")
            with self.local_settings(root):
                audit = cli.validate_preflight(request)
            expected = {str(Path(audit["files"][0]["local_path"]).name): audit["files"][0]["sha256"],
                        "job.slurm": audit["script_sha256"]}
            counts = {}
            def fake_digest(alias, remote_path):
                name = Path(remote_path).name
                counts[name] = counts.get(name, 0) + 1
                return (None, None) if counts[name] == 1 else (expected[name], None)
            def fake_remote(alias, script, timeout=60):
                self.assertNotIn("sbatch", script.lower())
                return CompletedProcess(["ssh"], 0, "", "")
            scp_calls = []
            def fake_run(command, **kwargs):
                if command and command[0] == "scp":
                    scp_calls.append(command)
                return CompletedProcess(command, 0, "", "")
            with self.local_settings(root):
                with patch.object(cli, "ensure_remote_workspace", return_value=True):
                    with patch.object(cli, "remote_file_digest", side_effect=fake_digest):
                        with patch.object(cli, "run_ssh", side_effect=fake_remote):
                            with patch.object(cli.subprocess, "run", side_effect=fake_run):
                                response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "PREPARED")
            self.assertEqual(len(scp_calls), 2)
            ledger = cli.ledger_api()
            _, saved = ledger.find_invocation(root, invocation_ref=request["invocation_ref"])
            self.assertEqual(saved["state"], "PREPARED")
            self.assertEqual(saved["package_sha256"], request["package"]["sha256"])
            with self.local_settings(root):
                with patch.object(cli, "run_ssh") as ssh:
                    with patch.object(cli.subprocess, "run", return_value=CompletedProcess(["bash"], 0, "", "")) as run:
                        second, second_code = cli.execute(request)
            self.assertEqual(second_code, cli.EXIT_OK)
            self.assertEqual(second["state"], "PREPARED")
            ssh.assert_not_called()
            self.assertFalse(any(call.args[0][0] == "scp" for call in run.call_args_list if call.args and call.args[0]))

    def test_submit_rejects_asserted_approval_without_real_one_time_credential(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "submit")
            self.create_prepared_record(root, request)
            request["authorization"] = {
                "decision": "APPROVED",
                "authorization_ref": "owner-said-yes",
                "package_sha256": request["package"]["sha256"],
                "calculation_operation": request["calculation"]["operation"],
            }
            with self.local_settings(root):
                with patch.object(cli, "run_ssh") as ssh:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["state"], "BLOCKED")
            self.assertEqual(response["diagnostics"][0]["code"], "SUBMIT_BLOCKED")
            ssh.assert_not_called()

    def test_submit_requires_exact_package_and_calculation_authorization_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "submit")
            record = self.create_prepared_record(root, request)
            token = "synthetic-one-time-token"
            auth = {
                "authorization_ref": "ucas-owner-approval:test",
                "credential_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "package_sha256": request["package"]["sha256"],
                "calculation_operation": "cp2k.geometry_optimization",
                "expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                "consumed_at_utc": None,
            }
            cli.ledger_api().update_invocation(root, request["invocation_ref"], {"authorization": auth})
            request["authorization"] = {
                "authorization_ref": auth["authorization_ref"], "credential": token,
                "package_sha256": auth["package_sha256"],
                "calculation_operation": request["calculation"]["operation"],
            }
            with self.local_settings(root):
                with patch.object(cli, "run_ssh") as ssh:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "SUBMIT_BLOCKED")
            ssh.assert_not_called()

    def test_submit_persists_before_sbatch_consumes_credential_and_reuses_job(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "submit")
            record = self.create_prepared_record(root, request)
            token = "one-time-owner-token"
            auth = {
                "authorization_ref": "ucas-owner-approval:good",
                "credential_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "package_sha256": request["package"]["sha256"],
                "calculation_operation": request["calculation"]["operation"],
                "expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                "consumed_at_utc": None,
            }
            cli.ledger_api().update_invocation(root, request["invocation_ref"], {"authorization": auth})
            request["authorization"] = {
                "authorization_ref": auth["authorization_ref"], "credential": token,
                "package_sha256": auth["package_sha256"],
                "calculation_operation": auth["calculation_operation"],
            }
            calls = []
            def fake_remote(alias, script, timeout=60):
                calls.append(script)
                self.assertIn("sbatch --parsable", script)
                return CompletedProcess(["ssh"], 0, "98127\n__UCAS_SBATCH_RC__0\n", "")
            def verified_digest(alias, path):
                path = str(path)
                if path.endswith("/.ucas-owner"):
                    return hashlib.sha256(("c" * 64).encode()).hexdigest(), None
                if path.endswith("/job.slurm"):
                    return record["generated_script_sha256"], None
                return request["package"]["inputs"][0]["sha256"], None
            with self.local_settings(root):
                with patch.object(cli, "remote_file_digest", side_effect=verified_digest):
                    with patch.object(cli, "run_ssh", side_effect=fake_remote):
                        response, code = cli.execute(request)
                        second, second_code = cli.execute(request)
                    self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "SUBMITTED")
            self.assertEqual(response["backend_job_ref"]["value"], "98127")
            self.assertEqual(second_code, cli.EXIT_OK)
            self.assertEqual(second["state"], "SUBMITTED")
            self.assertEqual(len(calls), 1)
            job_record = cli.ledger_api().load(cli.ledger_api().target_path(root, "98127"))
            self.assertEqual(job_record["invocation_ref"], request["invocation_ref"])
            self.assertIsNotNone(job_record["authorization"]["consumed_at_utc"])

    def test_submit_lost_response_enters_unknown_and_never_calls_sbatch_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "submit")
            record = self.create_prepared_record(root, request)
            token = "lost-response-token"
            auth = {
                "authorization_ref": "ucas-owner-approval:lost",
                "credential_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "package_sha256": request["package"]["sha256"],
                "calculation_operation": request["calculation"]["operation"],
                "expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                "consumed_at_utc": None,
            }
            cli.ledger_api().update_invocation(root, request["invocation_ref"], {"authorization": auth})
            request["authorization"] = {
                "authorization_ref": auth["authorization_ref"], "credential": token,
                "package_sha256": auth["package_sha256"],
                "calculation_operation": auth["calculation_operation"],
            }
            def verified_digest(alias, path):
                path = str(path)
                if path.endswith("/.ucas-owner"):
                    return hashlib.sha256(("c" * 64).encode()).hexdigest(), None
                if path.endswith("/job.slurm"):
                    return record["generated_script_sha256"], None
                return request["package"]["inputs"][0]["sha256"], None
            with self.local_settings(root):
                with patch.object(cli, "remote_file_digest", side_effect=verified_digest):
                    with patch.object(cli, "run_ssh", side_effect=TimeoutError("transport lost")) as ssh:
                        first, code = cli.execute(request)
                        second, second_code = cli.execute(request)
                    self.assertEqual(code, cli.EXIT_UNKNOWN)
            self.assertEqual(first["state"], "SUBMISSION_UNKNOWN")
            self.assertEqual(second_code, cli.EXIT_UNKNOWN)
            self.assertEqual(second["state"], "SUBMISSION_UNKNOWN")
            self.assertEqual(ssh.call_count, 1)

    def test_reconcile_finds_lost_submit_by_exact_invocation_marker(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "reconcile")
            record = self.create_prepared_record(root, request, state="SUBMISSION_UNKNOWN")
            job_name = record["remote"]["job_name"]
            def fake_remote(alias, script, timeout=60):
                self.assertIn("squeue", script)
                self.assertIn("sacct", script)
                self.assertNotIn("sbatch", script)
                return CompletedProcess(["ssh"], 0,
                    "__UCAS_SQUEUE_BEGIN__\n98128|" + job_name + "\n__UCAS_SACCT_BEGIN__\n", "")
            def fake_run(command, **kwargs):
                if "sync" in command:
                    return CompletedProcess(command, 0, "status=SUBMITTED\n", "")
                if "show" in command:
                    path = cli.ledger_api().target_path(root, "98128")
                    return CompletedProcess(command, 0, path.read_text(encoding="utf-8"), "")
                self.fail(f"Unexpected helper call {command}")
            with self.local_settings(root):
                with patch.object(cli, "run_ssh", side_effect=fake_remote):
                    with patch.object(cli.subprocess, "run", side_effect=fake_run):
                        response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["backend_job_ref"]["value"], "98128")
            self.assertEqual(response["state"], "SUBMITTED")

    def test_reconcile_zero_match_stays_unknown_without_resubmit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "reconcile")
            self.create_prepared_record(root, request, state="SUBMISSION_UNKNOWN")
            def fake_remote(alias, script, timeout=60):
                self.assertNotIn("sbatch", script)
                return CompletedProcess(["ssh"], 0, "__UCAS_SQUEUE_BEGIN__\n__UCAS_SACCT_BEGIN__\n", "")
            with self.local_settings(root):
                with patch.object(cli, "run_ssh", side_effect=fake_remote):
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_UNKNOWN)
            self.assertEqual(response["state"], "SUBMISSION_UNKNOWN")
            self.assertEqual(response["diagnostics"][0]["code"], "SUBMISSION_STILL_UNKNOWN")

    def test_collect_only_retrieves_declared_files_and_returns_hash_and_file_uri(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "collect")
            record = self.create_prepared_record(root, request, state="SUBMITTED", job_id="98129")
            output_bytes = {
                "cp2k.out": b"CP2K output fixture\n",
                "slurm-98129.out": b"Slurm stdout fixture\n",
            }
            hashes = {name: hashlib.sha256(data).hexdigest() for name, data in output_bytes.items()}
            def fake_remote_digest(alias, remote_path):
                if remote_path.endswith("/.ucas-owner"):
                    return hashlib.sha256(("c" * 64).encode()).hexdigest(), None
                if remote_path.endswith("/job.slurm"):
                    return record["generated_script_sha256"], None
                if Path(remote_path).name == "cp2k input.inp":
                    return request["package"]["inputs"][0]["sha256"], None
                return hashes[Path(remote_path).name], None
            def fake_status(req, *, reconciliation):
                return ({"state": "COMPLETED"}, cli.EXIT_OK)
            downloads = []
            def fake_run(command, **kwargs):
                if Path(str(command[0])).name == "bash":
                    self.assertEqual(command[1], "-n")
                    return CompletedProcess(command, 0, "", "")
                self.assertEqual(command[0], "scp")
                target = Path(command[-1])
                downloads.append(target)
                target.write_bytes(output_bytes[target.name])
                return CompletedProcess(command, 0, "", "")
            with self.local_settings(root):
                with patch.object(cli, "query_existing_job", side_effect=fake_status):
                    with patch.object(cli, "remote_file_digest", side_effect=fake_remote_digest):
                        with patch.object(cli.subprocess, "run", side_effect=fake_run):
                            response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "COMPLETED")
            self.assertEqual(len(response["outputs"]), 2)
            for output in response["outputs"]:
                path = Path(output["local_path"])
                self.assertTrue(path.is_file())
                self.assertTrue(output["uri"].startswith("file://"))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), output["sha256"])
            self.assertEqual(len(downloads), 2)
            record = cli.ledger_api().load(cli.ledger_api().target_path(root, "98129"))
            self.assertEqual(len(record["results"]), 2)

    def test_collect_does_not_retrieve_when_job_not_completed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root, "collect")
            self.create_prepared_record(root, request, state="SUBMITTED", job_id="98130")
            with self.local_settings(root):
                with patch.object(cli, "query_existing_job", return_value=({"state": "RUNNING"}, cli.EXIT_OK)):
                    with patch.object(cli, "remote_file_digest") as digest:
                        def fake_syntax_only(command, **kwargs):
                            return CompletedProcess(command, 0, "", "")
                        with patch.object(cli.subprocess, "run", side_effect=fake_syntax_only) as run:
                            response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "COLLECTION_REQUIRES_COMPLETED_JOB")
            digest.assert_not_called()
            self.assertFalse(any(
                call.args and call.args[0] and call.args[0][0] == "scp"
                for call in run.call_args_list
            ))

    def test_status_delegates_to_existing_job_record_helper(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ledger_dir = root / ".agents/skills/hpc-remote-workflow/.hpc/job-records"
            ledger_dir.mkdir(parents=True)
            record_path = ledger_dir / "778.json"
            record_path.write_text(json.dumps({
                "schema_version": 1, "job_id": "778", "status": "AWAITING_APPLICATION_CHECK",
                "slurm": {"state": "COMPLETED", "elapsed": "00:01:12", "exit_code": "0:0"},
                "application": {"normal_termination": None},
            }), encoding="utf-8")
            request = {
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "status",
                "job": {"job_id": "778"},
            }
            def fake_run(command, **kwargs):
                if "sync" in command:
                    return CompletedProcess(command, 0, "status=AWAITING_APPLICATION_CHECK\n", "")
                if "show" in command:
                    return CompletedProcess(command, 0, record_path.read_text(encoding="utf-8"), "")
                self.fail(f"Unexpected helper call {command}")
            with self.local_settings(root):
                with patch.object(cli.subprocess, "run", side_effect=fake_run):
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "AWAITING_VALIDATION")
            self.assertEqual(response["backend_job_ref"]["value"], "778")

    def test_confirmed_application_failure_maps_to_failed(self):
        record = {
            "status": "AWAITING_APPLICATION_CHECK",
            "slurm": {"state": "COMPLETED", "exit_code": "0:0"},
            "application": {"normal_termination": False},
        }
        self.assertEqual(cli.map_record_state(record), "FAILED")

    def test_status_uses_backend_local_connection_not_pipeline_runtime_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = root / ".agents/skills/hpc-remote-workflow/.hpc/job-records"
            ledger.mkdir(parents=True)
            record_path = ledger / "778.json"
            record_path.write_text(json.dumps({
                "schema_version": 1, "job_id": "778", "status": "RUNNING",
                "slurm": {"state": "RUNNING", "elapsed": "00:00:02", "exit_code": None},
                "application": {"normal_termination": None},
            }), encoding="utf-8")
            request = {
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "status",
                "job": {"job_id": "778"},
                "runtime": {"project_root": "/untrusted", "connection_alias": "hpc;rm -rf /"},
            }
            commands = []

            def fake_run(command, **kwargs):
                commands.append(command)
                if "sync" in command:
                    return CompletedProcess(command, 0, "status=RUNNING\n", "")
                if "show" in command:
                    return CompletedProcess(command, 0, record_path.read_text(encoding="utf-8"), "")
                self.fail(f"Unexpected helper invocation: {command}")

            with patch.object(cli, "local_connection_settings", return_value=(root, "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli.subprocess, "run", side_effect=fake_run):
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "RUNNING")
            self.assertEqual(len(commands), 2)
            self.assertIn("--connection-alias", commands[0])
            self.assertIn("hpc", commands[0])
            self.assertNotIn("--connection-alias", commands[1])
            self.assertFalse(any("untrusted" in str(command) or "rm -rf" in str(command) for command in commands))

    def test_response_does_not_echo_machine_local_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_request(root)
            with self.local_settings(root):
                response, _ = cli.execute(request)
            serialized = json.dumps(response)
            self.assertNotIn(str(root), serialized)
            self.assertNotIn("local_path", serialized)

    def make_validation_request(self, root: Path) -> dict:
        primary = root / "inputs" / "水相 cp2k.inp"
        dependency = root / "basis data" / "BASIS_MOLOPT"
        primary.parent.mkdir(parents=True, exist_ok=True)
        dependency.parent.mkdir(parents=True, exist_ok=True)
        primary.write_text("&GLOBAL\n  PROJECT demo\n&END GLOBAL\n", encoding="utf-8")
        dependency.write_text("BASIS fixture\n", encoding="utf-8")
        package = {
            "inputs": [{
                "artifact_ref": "artifact:primary", "local_path": str(primary),
                "sha256": hashlib.sha256(primary.read_bytes()).hexdigest(),
                "relative_path": "inputs/水相 cp2k.inp", "role": "primary_input",
                "format_id": "cp2k-input",
            }],
            "dependencies": [{
                "artifact_ref": "artifact:basis", "local_path": str(dependency),
                "sha256": hashlib.sha256(dependency.read_bytes()).hexdigest(),
                "relative_path": "basis data/BASIS_MOLOPT", "role": "dependency",
                "format_id": "cp2k-basis",
            }],
            "selected_outputs": ["energy", "cp2k-log"],
        }
        calculation = {"operation": "cp2k.energy", "method": "PBE"}
        package["sha256"] = cli.input_package_digest(package, calculation)
        return {
            "contract_version": "1.0", "backend_id": "ucas_hpc",
            "operation": "validate_input", "invocation_ref": "task-17-run-3-attempt-1",
            "pipeline": {"task_ref": "task-17", "run_ref": "run-3"},
            "calculation": calculation, "package": package,
        }

    def test_validate_input_calls_native_cp2k_check_with_verified_files(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_validation_request(Path(temp))
            exe_sha = "a" * 64
            expected_hashes = [row["sha256"] for row in request["package"]["inputs"] + request["package"]["dependencies"]]
            checked_output = "".join(
                f"__UCAS_INPUT_HASH_{index}__{digest}\n"
                for index, digest in enumerate(expected_hashes)
            ) + "CP2K input check successful\n"
            def fake_ssh(alias, script, timeout=60):
                if "__UCAS_CP2K_VERSION_BEGIN__" in script:
                    match = re.search(r'work_dir="\$HOME/([^"]+)"', script)
                    self.assertIsNotNone(match)
                    workdir = "/home/ucas/" + match.group(1)
                    return CompletedProcess(["ssh"], 0,
                        "__UCAS_WORKDIR__" + workdir + "\n"
                        "__UCAS_CP2K_VERSION_BEGIN__\nCP2K version 2025.2\n"
                        "__UCAS_CP2K_VERSION_END__\n"
                        f"__UCAS_CP2K_META__/public/software/cp2k-2025.2/exe/local/cp2k.psmp|{exe_sha}\n", "")
                if "mkdir -p" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                if "__UCAS_INPUT_HASH_" in script and "--check" in script:
                    return CompletedProcess(["ssh"], 0, checked_output, "")
                if "rm -rf --" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                self.fail(f"Unexpected remote script: {script}")
            scp_calls = []
            def fake_run(command, **kwargs):
                scp_calls.append(command)
                return CompletedProcess(command, 0, "", "")
            with self.local_settings(Path(temp)):
                with patch.object(cli, "run_ssh", side_effect=fake_ssh) as ssh:
                    with patch.object(cli.subprocess, "run", side_effect=fake_run):
                        response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertEqual(response["validation"]["cp2k_version"], "2025.2")
            self.assertEqual(response["validation"]["cp2k_executable_sha256"], exe_sha)
            self.assertEqual(response["validation"]["cp2k_check_status"], "passed")
            self.assertTrue(response["validation"]["temporary_workspace_cleaned"])
            self.assertEqual(len(scp_calls), 2)
            scripts = [call.args[1] for call in ssh.call_args_list]
            self.assertTrue(any("cp2k.psmp --check" in script for script in scripts))
            self.assertFalse(any("sbatch" in script.lower() for script in scripts))

    def test_validate_input_rejects_digest_mismatch_before_transport(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_validation_request(Path(temp))
            request["package"]["inputs"][0]["sha256"] = "0" * 64
            with self.local_settings(Path(temp)):
                with patch.object(cli, "run_ssh") as ssh, patch.object(cli.subprocess, "run") as run:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "INPUT_MANIFEST_INVALID")
            ssh.assert_not_called()
            run.assert_not_called()

    def test_validate_input_rejects_path_traversal_before_transport(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_validation_request(Path(temp))
            request["package"]["inputs"][0]["relative_path"] = "../outside.inp"
            request["package"]["sha256"] = cli.input_package_digest(request["package"], request["calculation"])
            with self.local_settings(Path(temp)):
                with patch.object(cli, "run_ssh") as ssh, patch.object(cli.subprocess, "run") as run:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "INPUT_MANIFEST_INVALID")
            ssh.assert_not_called()
            run.assert_not_called()

    def test_validate_input_cleans_temporary_workspace_after_scp_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_validation_request(Path(temp))
            scripts = []
            def fake_ssh(alias, script, timeout=60):
                scripts.append(script)
                if "__UCAS_CP2K_VERSION_BEGIN__" in script:
                    match = re.search(r'work_dir="\$HOME/([^"]+)"', script)
                    workdir = "/home/ucas/" + match.group(1)
                    return CompletedProcess(["ssh"], 0,
                        "__UCAS_WORKDIR__" + workdir + "\n"
                        "__UCAS_CP2K_VERSION_BEGIN__\nCP2K version 2025.2\n"
                        "__UCAS_CP2K_VERSION_END__\n"
                        f"__UCAS_CP2K_META__/public/cp2k.psmp|{'b' * 64}\n", "")
                return CompletedProcess(["ssh"], 0, "", "")
            def fail_scp(command, **kwargs):
                return CompletedProcess(command, 1, "", "transfer failed")
            with self.local_settings(Path(temp)):
                with patch.object(cli, "run_ssh", side_effect=fake_ssh):
                    with patch.object(cli.subprocess, "run", side_effect=fail_scp):
                        response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["diagnostics"][0]["code"], "INPUT_STAGING_FAILED")
            self.assertTrue(any("rm -rf --" in script for script in scripts))


    def make_cp2k_pipeline_request(self, root: Path, operation: str = "prepare") -> dict:
        self.write_project_config(root)
        input_path = root / "inputs" / "pipeline input.inp"
        input_path.parent.mkdir(parents=True, exist_ok=True)
        input_path.write_text("&GLOBAL\n  PROJECT pipeline_demo\n&END GLOBAL\n", encoding="utf-8")
        package = {
            "package_id": "pkg-native-test",
            "calculation_operation": "cp2k.energy",
            "resource_profile": "cp2k-test",
            "requested_outputs": ["cp2k_output", "slurm_stdout"],
            "inputs": [{
                "artifact_id": "artifact:pipeline-primary",
                "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
                "format_id": "cp2k-input",
                "role": "primary_input",
                "name": input_path.name,
                "local_path": str(input_path),
            }],
            "dependencies": [],
        }
        digest = cli.pipeline_package_digest(package)
        return {
            "contract_id": "pipeline-hpc-call",
            "contract_version": "1.0.0",
            "backend_id": "ucas",
            "engine_name": "cp2k",
            "operation": operation,
            "invocation_id": "inv-pipeline-17-attempt-1",
            "idempotency_key": "d" * 64,
            "pipeline_reference": {
                "project_run_id": "project-run-17",
                "workflow_run_id": "workflow-run-3",
                "task_id": "task-17",
                "stage_id": "energy",
            },
            "package": package,
            "package_sha256": digest,
            "authorization": None,
            "prepared_reference": None,
            "backend_job_reference": None,
        }

    def test_pipeline_shared_contract_capabilities_response_is_compatible(self):
        request = {
            "contract_id": "pipeline-hpc-call",
            "contract_version": "1.0.0",
            "backend_id": "ucas",
            "operation": "capabilities",
            "invocation_id": "inv-capabilities",
            "idempotency_key": "e" * 64,
            "pipeline_reference": {"task_id": "capabilities", "stage_id": "capabilities"},
            "package": None,
            "package_sha256": None,
            "authorization": None,
            "prepared_reference": None,
            "backend_job_reference": None,
        }
        with tempfile.TemporaryDirectory() as temp:
            request_path = Path(temp) / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["capabilities", "--request", str(request_path)])
        self.assertEqual(code, cli.EXIT_OK)
        response = json.loads(stdout.getvalue())
        self.assertEqual(response["contract_id"], "pipeline-hpc-call")
        self.assertEqual(response["contract_version"], "1.0.0")
        self.assertEqual(response["backend_id"], "ucas")
        self.assertEqual(response["invocation_id"], "inv-capabilities")
        self.assertEqual(response["state"], "READY")
        self.assertTrue({
            "preflight", "prepare", "validate_input", "submit", "status", "reconcile", "collect"
        }.issubset(set(response["capabilities"]["supported_operations"])))
        self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)

    def test_pipeline_package_identity_maps_to_backend_profile_and_ucas_template(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            raw = self.make_cp2k_pipeline_request(root, "prepare")
            with self.local_settings(root):
                normalized = cli.normalize_pipeline_request(raw, "prepare")
                audit = cli.validate_preflight(normalized)
            self.assertEqual(normalized["backend_id"], "ucas_hpc")
            self.assertEqual(normalized["invocation_ref"], raw["invocation_id"])
            self.assertEqual(normalized["package"]["sha256"], raw["package_sha256"])
            self.assertEqual(audit["package_sha256"], raw["package_sha256"])
            self.assertEqual(audit["resource_profile_id"], "cp2k-test")
            self.assertEqual(
                [item["role"] for item in audit["outputs"]],
                ["cp2k_output", "slurm_stdout"],
            )
            self.assertNotIn("script", raw["package"])

    def test_pipeline_validate_input_uses_pipeline_package_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            local = self.make_validation_request(root)
            primary = local["package"]["inputs"][0]
            dependency = local["package"]["dependencies"][0]
            package = {
                "package_id": "validate-user-supplied",
                "source_kind": "USER_SUPPLIED",
                "calculation_operation": "cp2k.validate_input",
                "resource_profile": "cp2k-test",
                "requested_outputs": [],
                "inputs": [{
                    "artifact_id": "artifact:primary",
                    "sha256": primary["sha256"],
                    "format_id": primary["format_id"],
                    "role": "primary_input",
                    "name": Path(primary["local_path"]).name,
                    "local_path": primary["local_path"],
                }],
                "dependencies": [{
                    "reference": "artifact:basis",
                    "sha256": dependency["sha256"],
                    "format_id": dependency["format_id"],
                    "role": "BASIS_MOLOPT",
                    "name": Path(dependency["local_path"]).name,
                    "local_path": dependency["local_path"],
                }],
            }
            digest = cli.pipeline_package_digest(package)
            raw = {
                "contract_id": "pipeline-hpc-call",
                "contract_version": "1.0.0",
                "backend_id": "ucas",
                "engine_name": "cp2k",
                "operation": "validate_input",
                "invocation_id": "inv-validate-user-deck",
                "idempotency_key": "f" * 64,
                "pipeline_reference": {"task_id": "task-17", "workflow_run_id": "run-3", "stage_id": "validate"},
                "package": package,
                "package_sha256": digest,
                "authorization": None,
                "prepared_reference": None,
                "backend_job_reference": None,
            }
            with self.local_settings(root):
                normalized = cli.normalize_pipeline_request(raw, "validate_input")
                manifest = cli.validate_cp2k_input_manifest(normalized)
            self.assertEqual(normalized["calculation"]["operation"], "cp2k.validate_input")
            self.assertEqual(manifest["package_sha256"], digest)
            self.assertEqual(manifest["files"][0]["role"], "primary_input")
            self.assertEqual(manifest["files"][1]["role"], "dependency")
            self.assertEqual(len(manifest["files"]), 2)


    def test_main_emits_exactly_one_json_response(self):
        with tempfile.TemporaryDirectory() as temp:
            request_path = Path(temp) / "request.json"
            request_path.write_text(json.dumps({
                "contract_version": "1.0", "backend_id": "ucas_hpc", "operation": "capabilities"
            }), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli.main(["--request", str(request_path)])
            self.assertEqual(code, cli.EXIT_OK)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["operation"], "capabilities")
            self.assertEqual(len(stdout.getvalue().strip().splitlines()), 1)


    def make_pipeline_request(self, engine: str, root: Path) -> dict:
        self.write_project_config(root)
        def descriptor(path: Path, artifact_id: str, role: str, name: str) -> dict:
            return {
                "artifact_id": artifact_id,
                "local_path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "format_id": "text/plain",
                "role": role,
                "name": name,
            }

        if engine == "orca":
            deck = root / "h2.inp"
            deck.write_text("! HF DEF2-SVP\n* xyz 0 1\nH 0 0 0\nH 0 0 0.74\n*\n", encoding="utf-8")
            inputs = [descriptor(deck, "ART-ORCA-INP", "primary_input", "h2.inp")]
            dependencies = []
            calculation_operation = "orca.energy"
        elif engine == "lammps":
            deck = root / "in.lammps"
            structure = root / "structure.data"
            potential = root / "CuZr.eam.alloy"
            sidecar = root / "potentials.sha256"
            deck.write_text(
                "units metal\natom_style atomic\nread_data structure.data\n"
                "pair_style eam/alloy\npair_coeff * * CuZr.eam.alloy Cu Zr\nrun 25\n",
                encoding="utf-8",
            )
            structure.write_text("LAMMPS data fixture\n", encoding="utf-8")
            potential.write_text("EAM potential fixture\n", encoding="utf-8")
            potential_sha = hashlib.sha256(potential.read_bytes()).hexdigest()
            sidecar.write_text(f"{potential_sha}  CuZr.eam.alloy\n", encoding="utf-8")
            inputs = [
                descriptor(deck, "ART-LMP-IN", "primary_input", "in.lammps"),
                descriptor(structure, "ART-LMP-STRUCTURE", "structure", "structure.data"),
            ]
            dependencies = [
                {
                    **descriptor(potential, "ART-LMP-POT", "potential", "CuZr.eam.alloy"),
                    "reference": "ART-LMP-POT",
                },
                {
                    **descriptor(sidecar, "ART-LMP-SHA", "potential_sidecar", "potentials.sha256"),
                    "reference": "ART-LMP-SHA",
                },
            ]
            calculation_operation = "lammps.minimize"
        else:
            raise AssertionError(engine)

        package = {
            "package_id": f"fixture-{engine}",
            "calculation_operation": calculation_operation,
            "resource_profile": "ucas-cpu",
            "inputs": inputs,
            "dependencies": dependencies,
            "requested_outputs": [],
        }
        identity = {
            "calculation_operation": package["calculation_operation"],
            "resource_profile": package["resource_profile"],
            "requested_outputs": [],
            "inputs": [
                {key: item.get(key) for key in ("artifact_id", "sha256", "format_id", "role")}
                for item in inputs
            ],
            "dependencies": [
                {key: item.get(key) for key in ("reference", "sha256", "format_id", "role", "name")}
                for item in dependencies
            ],
        }
        package_sha = hashlib.sha256(json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        package["package_sha256"] = package_sha
        return {
            "contract_id": "pipeline-hpc-call",
            "contract_version": "1.0.0",
            "backend_id": "ucas",
            "engine_name": engine,
            "operation": "validate_input",
            "invocation_id": f"inv-{engine}-test",
            "idempotency_key": f"idem-{engine}-test",
            "pipeline_reference": {"task_id": f"task-{engine}", "workflow_run_id": "run-1", "stage_id": "validate"},
            "package": package,
            "package_sha256": package_sha,
        }

    @staticmethod
    def fake_engine_init_output(script: str, engine: str) -> str:
        match = re.search(r'work_dir="\$HOME/([^"]+)"', script)
        if match is None:
            raise AssertionError("private remote work directory was not declared")
        workdir = "/home/ucas/" + match.group(1)
        mpi = (
            "__UCAS_MPI_BEGIN__Open MPI v5.0.9\nOpenRTE 5.0.9__UCAS_MPI_END__\n"
            if engine == "orca" else ""
        )
        packages = (
            "__UCAS_LAMMPS_PACKAGES_BEGIN__MANYBODY REAXFF MOLECULE KSPACE EXTRA-PAIR ML-IAP__UCAS_LAMMPS_PACKAGES_END__\n"
            if engine == "lammps" else ""
        )
        return (
            mpi + packages
            + "__UCAS_ENGINE_META__/public/software/" + engine + "/bin/"
            + ("orca" if engine == "orca" else "lmp")
            + "|" + ("a" if engine == "orca" else "b") * 64 + "\n"
            + "__UCAS_WORKDIR__" + workdir + "\n"
        )

    def test_pipeline_engine_name_is_normalized_and_mismatch_fails_closed(self):
        request = self.make_pipeline_request("orca", Path(tempfile.mkdtemp()))
        request["engine_name"] = "ORCA"
        cli.validate_request_envelope(request)
        self.assertEqual(cli.response_base(request, "READY")["engine_name"], "orca")
        request["engine_name"] = "lammps"
        with patch.object(cli, "run_ssh") as ssh:
            with self.assertRaisesRegex(cli.RequestError, "does not match calculation_operation"):
                cli.validate_request_envelope(request)
            from ucas_multi_engine import MultiEngineValidationError, validate_engine_name
            with self.assertRaisesRegex(MultiEngineValidationError, "calculation_operation must begin"):
                validate_engine_name("orca", "orca:unexpected")
            self.assertEqual(validate_engine_name("ORCA", "orca.energy"), "orca")
            with self.assertRaisesRegex(MultiEngineValidationError, "calculation_operation is required"):
                validate_engine_name("orca", None, required=True)
        ssh.assert_not_called()

    def test_orca_preflight_checks_deck_and_remote_openmpi_module(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_pipeline_request("orca", Path(temp))
            output = (
                "__UCAS_MPI_BEGIN__Open MPI v5.0.9__UCAS_MPI_END__\n"
                "__UCAS_ENGINE_META__/public/software/orca/bin/orca|" + "a" * 64 + "\n"
            )
            with patch.object(cli, "local_connection_settings", return_value=(Path(temp), "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli, "run_ssh", return_value=CompletedProcess(["ssh"], 0, output, "")) as ssh:
                    response, code = cli.execute({
                        **request, "operation": "preflight",
                        "invocation_id": "inv-orca-preflight",
                        "idempotency_key": "idem-orca-preflight",
                    })
            self.assertEqual(code, cli.EXIT_OK, response.get("diagnostics"))
            self.assertEqual(response["state"], "READY")
            self.assertEqual(response["preflight"]["module_name"], "orca/6.1.0")
            self.assertIn("Open MPI", response["preflight"]["openmpi_version_evidence"])
            ssh.assert_called_once()
            self.assertIn("module load orca/6.1.0", ssh.call_args.args[1])
            self.assertNotIn("sbatch", ssh.call_args.args[1])

    def test_orca_validate_input_uses_mocked_transport_and_cleans_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("orca", root)
            scripts = []
            staged = []

            def fake_ssh(alias, script, timeout=60):
                scripts.append(script)
                if "work_dir=" in script and "__UCAS_WORKDIR__" in script:
                    return CompletedProcess(["ssh"], 0, self.fake_engine_init_output(script, "orca"), "")
                if "mkdir -p" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                if "__UCAS_INPUT_HASH_" in script:
                    rows = request["package"]["inputs"] + request["package"]["dependencies"]
                    hashes = "".join(
                        f"__UCAS_INPUT_HASH_{i}__{row['sha256']}\n"
                        for i, row in enumerate(rows)
                    )
                    return CompletedProcess(["ssh"], 0, hashes, "")
                if "rm -rf --" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                self.fail(f"Unexpected mocked ORCA command: {script}")

            def fake_scp(command, **kwargs):
                staged.append(command)
                return CompletedProcess(command, 0, "", "")

            with patch.object(cli, "local_connection_settings", return_value=(root, "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli, "run_ssh", side_effect=fake_ssh):
                    with patch.object(cli.subprocess, "run", side_effect=fake_scp):
                        response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertEqual(response["validation"]["engine_name"], "orca")
            self.assertEqual(response["validation"]["deck_status"], "passed")
            self.assertIn("Open MPI", response["validation"]["openmpi_version_evidence"])
            self.assertTrue(response["validation"]["temporary_workspace_cleaned"])
            self.assertEqual(len(staged), 1)
            self.assertTrue(all(call[0] == "scp" for call in staged))
            joined = "\n".join(scripts)
            self.assertNotIn("sbatch", joined)
            self.assertNotIn("srun", joined)
            self.assertIn("rm -rf --", joined)

    def test_lammps_preflight_checks_structure_and_potential_sidecar_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_pipeline_request("lammps", Path(temp))
            output = "__UCAS_LAMMPS_PACKAGES_BEGIN__MANYBODY REAXFF MOLECULE KSPACE EXTRA-PAIR ML-IAP__UCAS_LAMMPS_PACKAGES_END__\n" + "__UCAS_ENGINE_META__/public/software/lammps/bin/lmp|" + "b" * 64 + "\n"
            with patch.object(cli, "local_connection_settings", return_value=(Path(temp), "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli, "run_ssh", return_value=CompletedProcess(["ssh"], 0, output, "")) as ssh:
                    response, code = cli.execute({
                        **request, "operation": "preflight",
                        "invocation_id": "inv-lmp-preflight",
                        "idempotency_key": "idem-lmp-preflight",
                    })
            self.assertEqual(code, cli.EXIT_OK, response.get("diagnostics"))
            self.assertEqual(response["state"], "READY")
            self.assertEqual(response["preflight"]["module_name"], "lammps/22Jul2025")
            self.assertEqual(
                response["preflight"]["detected_packages"],
                ["EXTRA-PAIR", "KSPACE", "MANYBODY", "ML-IAP", "MOLECULE", "REAXFF"],
            )
            self.assertEqual(response["preflight"]["required_packages"], ["MANYBODY"])
            self.assertIn("command -v lmp_mpi", ssh.call_args.args[1])
            self.assertIn('"$exe" -h', ssh.call_args.args[1])
            self.assertIn("Installed packages:", ssh.call_args.args[1])
            self.assertIn("module use /public/software/oneapi-2025.2/modulefiles", ssh.call_args.args[1])

    def test_lammps_validate_input_runs_remote_run_zero_with_mocked_transfer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("lammps", root)
            scripts = []
            staged = []

            def fake_ssh(alias, script, timeout=60):
                scripts.append(script)
                if "work_dir=" in script and "__UCAS_WORKDIR__" in script:
                    return CompletedProcess(["ssh"], 0, self.fake_engine_init_output(script, "lammps"), "")
                if "mkdir -p" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                if "__UCAS_INPUT_HASH_" in script and "-in .ucas-validation.in" in script:
                    expected_hashes = re.findall(r'\[ "\$actual" = ([0-9a-f]{64}) \]', script)
                    hashes = "".join(
                        f"__UCAS_INPUT_HASH_{i}__{digest}\n"
                        for i, digest in enumerate(expected_hashes)
                    )
                    return CompletedProcess(
                        ["ssh"], 0, hashes + "Loop time of 0.000001 on 1 procs for 0 steps\n", ""
                    )
                if "rm -rf --" in script:
                    return CompletedProcess(["ssh"], 0, "", "")
                self.fail(f"Unexpected mocked LAMMPS command: {script}")

            def fake_scp(command, **kwargs):
                staged.append(command)
                return CompletedProcess(command, 0, "", "")

            with patch.object(cli, "local_connection_settings", return_value=(root, "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli, "run_ssh", side_effect=fake_ssh):
                    with patch.object(cli.subprocess, "run", side_effect=fake_scp):
                        response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            self.assertEqual(response["validation"]["dry_run_status"], "passed")
            self.assertEqual(response["validation"]["dry_run_command"], "lmp -in .ucas-validation.in")
            self.assertTrue(response["validation"]["temporary_workspace_cleaned"])
            self.assertEqual(len(staged), 5)  # in.lammps, structure.data, potential, sidecar and generated run-0 deck
            check_script = next(script for script in scripts if "-in .ucas-validation.in" in script)
            self.assertIn('"$exe_abs" -in .ucas-validation.in', check_script)
            self.assertIn("run 25", (root / "in.lammps").read_text(encoding="utf-8"))
            self.assertIn(".ucas-validation.in", staged[-1][-1])
            self.assertNotIn("sbatch", "\n".join(scripts))

    def test_lammps_run_zero_rejects_hidden_conditional_and_continued_run_commands(self):
        from ucas_multi_engine import MultiEngineValidationError, _package_digest, validate_package
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("lammps", root)
            deck = Path(request["package"]["inputs"][0]["local_path"])
            unsafe_decks = (
                'if "1 == 1" then "run 100"\n',
                "run 100 &\n  every 5\n",
                'variable n equal 1\nprint "run 100"\n',
                "read_data structure.data\nread_data /etc/passwd\n",
            )
            for unsafe in unsafe_decks:
                original = (
                    "units metal\natom_style atomic\nread_data structure.data\n"
                    "pair_style eam/alloy\npair_coeff * * CuZr.eam.alloy Cu Zr\n" + unsafe
                )
                deck.write_text(original, encoding="utf-8")
                request["package"]["inputs"][0]["sha256"] = hashlib.sha256(deck.read_bytes()).hexdigest()
                digest = _package_digest(request["package"])
                request["package"]["package_sha256"] = digest
                with self.subTest(unsafe=unsafe), self.assertRaises(MultiEngineValidationError):
                    validate_package("lammps", request["package"], digest)

    def test_lammps_rejects_potential_sidecar_digest_mismatch_before_transport(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("lammps", root)
            sidecar = Path(request["package"]["dependencies"][1]["local_path"])
            sidecar.write_text("0" * 64 + "  CuZr.eam.alloy\n", encoding="utf-8")
            # Update the sidecar file's declared byte digest and canonical package digest.
            request["package"]["dependencies"][1]["sha256"] = hashlib.sha256(sidecar.read_bytes()).hexdigest()
            identity = {
                "calculation_operation": request["package"]["calculation_operation"],
                "resource_profile": request["package"]["resource_profile"],
                "requested_outputs": [],
                "inputs": [
                    {key: item.get(key) for key in ("artifact_id", "sha256", "format_id", "role")}
                    for item in request["package"]["inputs"]
                ],
                "dependencies": [
                    {key: item.get(key) for key in ("reference", "sha256", "format_id", "role", "name")}
                    for item in request["package"]["dependencies"]
                ],
            }
            digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
            request["package"]["package_sha256"] = digest
            request["package_sha256"] = digest
            with patch.object(cli, "local_connection_settings", return_value=(root, "hpc", "cp2k/2025.2-openmpi")):
                with patch.object(cli, "run_ssh") as ssh, patch.object(cli.subprocess, "run") as scp:
                    response, code = cli.execute(request)
            self.assertEqual(code, cli.EXIT_BLOCKED)
            self.assertEqual(response["state"], "BLOCKED")
            self.assertIn("potential sidecar SHA-256 mismatch", response["diagnostics"][0]["message"])
            ssh.assert_not_called()
            scp.assert_not_called()

    def test_slurm_templates_render_engine_module_and_orca_absolute_executable(self):
        from ucas_multi_engine import render_slurm_template
        orca_template = (
            ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "templates" / "slurm"
            / "orca-6.1.0-openmpi.slurm"
        ).read_text(encoding="utf-8")
        lammps_template = (
            ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "templates" / "slurm"
            / "lammps-22jul2025-mpi.slurm"
        ).read_text(encoding="utf-8")
        orca_rendered = render_slurm_template(orca_template, {
            "ORCA_MODULE": "orca/6.1.0",
            "ORCA_ABSOLUTE_PATH": "/public/software/orca/bin/orca",
        })
        lammps_rendered = render_slurm_template(lammps_template, {
            "LAMMPS_MODULE": "lammps/22Jul2025",
        })
        self.assertNotIn("@@", orca_rendered + lammps_rendered)
        self.assertIn('ORCA_BIN="/public/software/orca/bin/orca"', orca_rendered)
        self.assertIn("export OMP_NUM_THREADS=1", orca_rendered)
        self.assertIn("OMPI_MCA_hwloc_base_binding_policy=core", orca_rendered)
        self.assertIn("module load lammps/22Jul2025", lammps_rendered)
        self.assertIn("command -v mpirun", lammps_rendered)
        self.assertIn('mpirun -np "${SLURM_NTASKS:?SLURM_NTASKS is not set}" "$LMP_BIN" -in "$INPUT"', lammps_rendered)
        self.assertNotIn("srun --ntasks", lammps_rendered)
        with self.assertRaisesRegex(ValueError, "absolute POSIX path"):
            render_slurm_template(orca_template, {
                "ORCA_MODULE": "orca/6.1.0",
                "ORCA_ABSOLUTE_PATH": "relative/orca",
            })



    def test_orca_slurm_template_has_valid_lf_bash_and_required_guards(self):
        from ucas_multi_engine import render_slurm_template

        template_path = (
            ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "templates" / "slurm"
            / "orca-6.1.0-openmpi.slurm"
        )
        raw_template = template_path.read_bytes()
        self.assertNotIn(bytes([13]), raw_template, "ORCA Slurm template must use LF-only line endings")
        template = raw_template.decode("utf-8")
        rendered = render_slurm_template(template, {
            "ORCA_MODULE": "orca/6.1.0",
            "ORCA_ABSOLUTE_PATH": "/public/software/orca/bin/orca",
        })

        required_fragments = (
            'SUBMIT_DIR="' + chr(36) + '{SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"',
            "JOB_TAG=",
            "SLURM_JOB_ID:-",
            'SCRATCH_DIR="' + chr(36) + '{SLURM_TMPDIR}/orca-run-' + chr(36) + '{JOB_TAG}"',
            'SCRATCH_DIR="' + chr(36) + '{SUBMIT_DIR}/.orca_run_' + chr(36) + '{JOB_TAG}"',
            'export TMPDIR="$SCRATCH_DIR"',
            'export ORCA_TMPDIR="$SCRATCH_DIR"',
            "shopt -s nullglob",
            'ORCA_RC=$?',
            'if [[ "$ORCA_RC" -ne 0 ]]; then',
            'grep -q "ORCA TERMINATED NORMALLY" "$OUTPUT_PATH"',
            "trap cleanup EXIT",
        )
        for fragment in required_fragments:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, rendered)
        self.assertNotRegex(rendered, r"(?m)^\s*(?:mpirun|srun)\b")
        self.assertLess(
            rendered.index('if [[ "$ORCA_RC" -ne 0 ]]'),
            rendered.index('grep -q "ORCA TERMINATED NORMALLY" "$OUTPUT_PATH"'),
        )

        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required for the ORCA template syntax check")
        with tempfile.TemporaryDirectory() as temp:
            script_path = Path(temp) / "orca-rendered.slurm"
            script_path.write_bytes(rendered.encode("utf-8"))
            bash_script_path = str(script_path)
            if os.name == "nt":
                cygpath = shutil.which("cygpath")
                if cygpath is None:
                    self.skipTest("cygpath is required to run bash from Git Bash on Windows")
                bash_script_path = subprocess.check_output(
                    [cygpath, "-u", str(script_path)], text=True
                ).strip()
            checked = subprocess.run(
                [bash, "-n", bash_script_path],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_orca_jobs_use_isolated_scratch_and_preserve_exit_codes_offline(self):
        from ucas_multi_engine import render_slurm_template

        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is required for the offline ORCA execution test")

        def shell_path(path: Path) -> str:
            if os.name != "nt":
                return str(path)
            cygpath = shutil.which("cygpath")
            if cygpath is None:
                self.skipTest("cygpath is required to run bash from Git Bash on Windows")
            return subprocess.check_output(
                [cygpath, "-u", str(path)], text=True
            ).strip()

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            submit_dir = root / "submit"
            local_scratch = root / "node-local"
            submit_dir.mkdir()
            local_scratch.mkdir()
            (submit_dir / "orca.inp").write_text("! HF DEF2-SVP\n", encoding="utf-8")
            (submit_dir / "geometry.xyz").write_text(
                "2\nH2\nH 0 0 0\nH 0 0 0.74\n", encoding="utf-8"
            )
            nested = submit_dir / "nested"
            nested.mkdir()
            (nested / "must-not-be-staged.xyz").write_text("ignored\n", encoding="utf-8")

            preexisting_temp = submit_dir / "preexisting.tmp"
            preexisting_temp.write_text("keep out of scratch\n", encoding="utf-8")
            preexisting_slurm_output = submit_dir / "slurm-999.out"
            preexisting_slurm_output.write_text("keep out of scratch\n", encoding="utf-8")
            preexisting_scratch = submit_dir / ".orca_run_stale"
            preexisting_scratch.mkdir()
            (preexisting_scratch / "stale.dat").write_text("keep out of scratch\n", encoding="utf-8")

            fake_orca = root / "fake-orca"
            fake_orca.write_bytes(
                """#!/usr/bin/env bash
set -eu
[[ -f geometry.xyz ]] || exit 88
[[ ! -e nested ]] || exit 89
[[ ! -e preexisting.tmp ]] || exit 90
[[ ! -e slurm-999.out ]] || exit 91
[[ ! -e .orca_run_stale ]] || exit 92
printf '%s\\n' "$TMPDIR" "$ORCA_TMPDIR" > "env-${SLURM_JOB_ID}.txt"
printf 'temporary\\n' > "run-${SLURM_JOB_ID}.tmp"
printf 'temporary\\n' > "foo.SHARKINP.tmp"
printf 'checkpoint\\n' > "result-${SLURM_JOB_ID}.gbw"
sleep 0.25
if [[ "${FAKE_ORCA_NORMAL:-1}" == "1" ]]; then
    echo "ORCA TERMINATED NORMALLY"
else
    echo "ORCA output without the normal-termination marker"
fi
exit "${FAKE_ORCA_EXIT:-0}"
""".encode("utf-8")
            )
            fake_orca.chmod(0o755)

            template_path = (
                ROOT / ".agents" / "skills" / "hpc-remote-workflow" / "templates" / "slurm"
                / "orca-6.1.0-openmpi.slurm"
            )
            rendered = render_slurm_template(
                template_path.read_text(encoding="utf-8"),
                {
                    "ORCA_MODULE": "orca/6.1.0",
                    "ORCA_ABSOLUTE_PATH": shell_path(fake_orca),
                },
            )
            local_lines = []
            for line in rendered.splitlines():
                if line == "source /etc/profile.d/modules.sh":
                    local_lines.append(":")
                elif line.startswith("module use ") or line.startswith("module load "):
                    local_lines.append(":")
                else:
                    local_lines.append(line)
            job_script = root / "orca-test.slurm"
            job_script.write_bytes(("\n".join(local_lines) + "\n").encode("utf-8"))
            job_script_arg = shell_path(job_script)
            submit_dir_arg = shell_path(submit_dir)
            local_scratch_arg = shell_path(local_scratch)

            cases = (
                {
                    "job_id": "83001",
                    "nodes": "1",
                    "exit": "0",
                    "normal": "1",
                    "expected": 0,
                    "scratch": local_scratch / "orca-run-83001",
                },
                {
                    "job_id": "83002",
                    "nodes": "2",
                    "exit": "7",
                    "normal": "1",
                    "expected": 7,
                    "scratch": submit_dir / ".orca_run_83002",
                },
            )

            running = []
            for case in cases:
                env = os.environ.copy()
                env.update({
                    "SLURM_SUBMIT_DIR": submit_dir_arg,
                    "SLURM_JOB_ID": case["job_id"],
                    "SLURM_NNODES": case["nodes"],
                    "SLURM_TMPDIR": local_scratch_arg,
                    "FAKE_ORCA_EXIT": case["exit"],
                    "FAKE_ORCA_NORMAL": case["normal"],
                })
                process = subprocess.Popen(
                    [bash, job_script_arg, "orca.inp", f"orca-{case['job_id']}.out"],
                    cwd=submit_dir,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                running.append((case, process))

            for case, process in running:
                stdout, stderr = process.communicate(timeout=30)
                with self.subTest(job_id=case["job_id"]):
                    self.assertEqual(
                        process.returncode,
                        case["expected"],
                        f"stdout={stdout}\nstderr={stderr}",
                    )
                    self.assertTrue(
                        (submit_dir / f"result-{case['job_id']}.gbw").is_file(),
                        "generated non-temporary artifacts must be copied back",
                    )
                    env_lines = (submit_dir / f"env-{case['job_id']}.txt").read_text(
                        encoding="utf-8"
                    ).splitlines()
                    self.assertEqual(len(env_lines), 2)
                    self.assertEqual(env_lines[0], env_lines[1])
                    self.assertEqual(env_lines[0], shell_path(case["scratch"]))
                    self.assertFalse(case["scratch"].exists(), "job scratch must be cleaned")
                    self.assertTrue((submit_dir / f"orca-{case['job_id']}.out").is_file())
                    if case["expected"] == 7:
                        self.assertIn("ERROR: ORCA exited with status 7", stderr)
                        self.assertIn(
                            "ORCA TERMINATED NORMALLY",
                            (submit_dir / f"orca-{case['job_id']}.out").read_text(
                                encoding="utf-8"
                            ),
                        )

            missing_marker_env = os.environ.copy()
            missing_marker_env.update({
                "SLURM_SUBMIT_DIR": submit_dir_arg,
                "SLURM_JOB_ID": "83003",
                "SLURM_NNODES": "1",
                "SLURM_TMPDIR": local_scratch_arg,
                "FAKE_ORCA_EXIT": "0",
                "FAKE_ORCA_NORMAL": "0",
            })
            missing_marker = subprocess.run(
                [bash, job_script_arg, "orca.inp", "orca-83003.out"],
                cwd=submit_dir,
                env=missing_marker_env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(missing_marker.returncode, 12, missing_marker.stderr)
            self.assertIn(
                "ERROR: ORCA normal-termination marker not found",
                missing_marker.stderr,
            )
            self.assertNotIn(
                "ORCA TERMINATED NORMALLY",
                (submit_dir / "orca-83003.out").read_text(encoding="utf-8"),
            )
            self.assertFalse((local_scratch / "orca-run-83003").exists())

            self.assertEqual(
                preexisting_temp.read_text(encoding="utf-8"),
                "keep out of scratch\n",
            )
            preexisting_temp.unlink()
            self.assertTrue(preexisting_slurm_output.is_file())
            self.assertTrue((preexisting_scratch / "stale.dat").is_file())

            remaining_temp_files = [
                path.name
                for path in submit_dir.iterdir()
                if path.is_file()
                and (path.name.endswith(".tmp") or "SHARKINP" in path.name)
            ]
            self.assertEqual(remaining_temp_files, [])

    def test_orca_xyzfile_must_be_an_explicit_dependency(self):
        from ucas_multi_engine import MultiEngineValidationError, _package_digest, validate_package
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("orca", root)
            deck = Path(request["package"]["inputs"][0]["local_path"])
            deck.write_text("! HF DEF2-SVP\n* xyzfile 0 1 h2.xyz\n", encoding="utf-8")
            request["package"]["inputs"][0]["sha256"] = hashlib.sha256(deck.read_bytes()).hexdigest()
            with self.assertRaisesRegex(MultiEngineValidationError, "coordinates must be declared"):
                validate_package("orca", request["package"], "0" * 64)

            coords = root / "h2.xyz"
            coords.write_text("2\nH2\nH 0 0 0\nH 0 0 0.74\n", encoding="utf-8")
            request["package"]["dependencies"] = [{
                "reference": "ART-ORCA-XYZ",
                "local_path": str(coords),
                "sha256": hashlib.sha256(coords.read_bytes()).hexdigest(),
                "format_id": "xyz",
                "role": "coordinate_file",
                "name": "h2.xyz",
            }]
            digest = _package_digest(request["package"])
            request["package"]["package_sha256"] = digest
            validated = validate_package("orca", request["package"], digest)
            self.assertEqual(validated["package_sha256"], digest)
            self.assertEqual(len(validated["files"]), 2)

    def test_lammps_structure_path_must_match_root_level_dry_run_path(self):
        from ucas_multi_engine import MultiEngineValidationError, validate_package
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = self.make_pipeline_request("lammps", root)
            request["package"]["inputs"][1]["name"] = "structures/structure.data"
            with self.assertRaisesRegex(MultiEngineValidationError, "root-level structure.data"):
                validate_package(
                    "lammps", request["package"],
                    request["package"]["package_sha256"],
                )

    def test_request_and_response_schemas_publish_engine_name(self):
        request_schema = json.loads(
            (ROOT / "docs" / "ucas-hpc-request.schema.json").read_text(encoding="utf-8")
        )
        response_schema = json.loads(
            (ROOT / "docs" / "ucas-hpc-response.schema.json").read_text(encoding="utf-8")
        )

        def resolve_local_ref(document: dict, node: dict) -> dict:
            """Resolve a local JSON Schema $ref through this document's $defs."""
            resolved = node
            visited = set()
            while isinstance(resolved, dict) and "$ref" in resolved:
                reference = resolved["$ref"]
                self.assertTrue(
                    reference.startswith("#/$defs/"),
                    f"Expected a local $defs reference, got {reference!r}",
                )
                definition_name = reference.rsplit("/", 1)[-1]
                self.assertNotIn(definition_name, visited, "Cyclic local schema reference")
                visited.add(definition_name)
                self.assertIn(definition_name, document["$defs"])
                resolved = document["$defs"][definition_name]
            return resolved

        self.assertEqual(len(request_schema["oneOf"]), 2)
        self.assertEqual(len(response_schema["oneOf"]), 2)

        request_branches = [
            resolve_local_ref(request_schema, branch)
            for branch in request_schema["oneOf"]
        ]
        for schema in request_branches:
            self.assertIn("engine_name", schema["properties"])
            self.assertEqual(
                schema["properties"]["engine_name"]["enum"],
                ["cp2k", "orca", "lammps"],
            )

        response_branches = [
            resolve_local_ref(response_schema, branch)
            for branch in response_schema["oneOf"]
        ]
        for schema in response_branches:
            self.assertIn("engine_name", schema["properties"])

        pipeline_request = next(
            schema for schema in request_branches
            if "pipeline_reference" in schema.get("properties", {})
        )
        package_union = pipeline_request["properties"]["package"]
        pipeline_package_ref = next(
            option for option in package_union["oneOf"] if "$ref" in option
        )
        pipeline_package = resolve_local_ref(request_schema, pipeline_package_ref)
        package_properties = pipeline_package["properties"]

        self.assertEqual(
            package_properties["requested_outputs"]["items"]["minLength"], 1
        )
        input_schema = resolve_local_ref(
            request_schema, package_properties["inputs"]["items"]
        )
        dependency_schema = resolve_local_ref(
            request_schema, package_properties["dependencies"]["items"]
        )
        self.assertIn("artifact_id", input_schema["properties"])
        self.assertIn("reference", dependency_schema["properties"])

    def test_multiengine_rejects_nonportable_remote_names_and_invalid_requested_outputs(self):
        from ucas_multi_engine import MultiEngineValidationError, validate_package
        with tempfile.TemporaryDirectory() as temp:
            request = self.make_pipeline_request("orca", Path(temp))
            package = request["package"]
            digest = package["package_sha256"]
            for name in ("h2 deck.inp", "h2;echo.inp", "sub dir/h2.inp"):
                package["inputs"][0]["name"] = name
                with self.subTest(name=name):
                    with self.assertRaisesRegex(MultiEngineValidationError, "SCP-portable path components"):
                        validate_package("orca", package, digest)
            package["inputs"][0]["name"] = "h2.inp"
            for outputs in ([1], [""], [None]):
                package["requested_outputs"] = outputs
                with self.subTest(requested_outputs=outputs):
                    with self.assertRaisesRegex(MultiEngineValidationError, "requested_outputs must be an array of non-empty strings"):
                        validate_package("orca", package, digest)

    def test_multiengine_requires_artifact_ids_for_inputs_and_references_for_dependencies(self):
        from ucas_multi_engine import MultiEngineValidationError, validate_package
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            input_request = self.make_pipeline_request("lammps", root)
            input_row = input_request["package"]["inputs"][0]
            input_row["reference"] = input_row.pop("artifact_id")
            with self.assertRaisesRegex(MultiEngineValidationError, r"package\.inputs\[0\]\.artifact_id"):
                validate_package("lammps", input_request["package"], input_request["package"]["package_sha256"])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dependency_request = self.make_pipeline_request("lammps", root)
            dependency_row = dependency_request["package"]["dependencies"][0]
            dependency_row["artifact_id"] = dependency_row.pop("reference")
            with self.assertRaisesRegex(MultiEngineValidationError, r"package\.dependencies\[0\]\.reference"):
                validate_package("lammps", dependency_request["package"], dependency_request["package"]["package_sha256"])

    def test_pipeline_rejects_conflicting_package_digest_locations(self):
        request = {
            "package": {"package_sha256": "a" * 64},
            "package_sha256": "b" * 64,
        }
        with self.assertRaisesRegex(cli.RequestError, "differs from package.package_sha256"):
            cli._pipeline_package_sha(request)

    def test_shared_cp2k_validate_input_delegates_to_legacy_cp2k_check_without_filename_restriction(self):
        from ucas_multi_engine import _package_digest
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            deck = root / "legacy-cp2k-deck.data"
            deck.write_text("&GLOBAL\n  PROJECT shared_cp2k\n&END GLOBAL\n", encoding="utf-8")
            package = {
                "package_id": "pkg-cp2k-shared",
                "calculation_operation": "cp2k.geo_opt",
                "resource_profile": "ucas-cpu",
                "inputs": [{
                    "artifact_id": "ART-CP2K",
                    "local_path": str(deck),
                    "sha256": hashlib.sha256(deck.read_bytes()).hexdigest(),
                    "format_id": "cp2k_input",
                    "role": "primary_input",
                    "name": deck.name,
                }],
                "dependencies": [],
                "requested_outputs": [],
            }
            package_sha = _package_digest(package)
            package["package_sha256"] = package_sha
            request = {
                "contract_id": "pipeline-hpc-call",
                "contract_version": "1.0.0",
                "backend_id": "ucas",
                "engine_name": "CP2K",
                "operation": "validate_input",
                "invocation_id": "inv-cp2k-shared",
                "idempotency_key": "idem-cp2k-shared",
                "pipeline_reference": {"task_id": "task-cp2k", "workflow_run_id": "run-1"},
                "package": package,
                "package_sha256": package_sha,
            }
            legacy_receipt = {
                "state": "VALIDATED",
                "validation": {
                    "cp2k_version": "2025.2",
                    "cp2k_executable_path": "/public/software/cp2k/bin/cp2k.psmp",
                    "cp2k_executable_sha256": "a" * 64,
                    "cp2k_check_status": "passed",
                    "cp2k_check_output": "Input syntax OK",
                },
                "input_digests": [{"artifact_ref": "ART-CP2K", "sha256": package["inputs"][0]["sha256"]}],
                "diagnostics": [],
            }
            with patch.object(cli, "validate_input", return_value=(legacy_receipt, cli.EXIT_OK)) as legacy:
                response, code = cli.pipeline_validate_input(request)
            self.assertEqual(code, cli.EXIT_OK)
            self.assertEqual(response["state"], "VALIDATED")
            legacy_request = legacy.call_args.args[0]
            self.assertEqual(legacy_request["calculation"]["operation"], "cp2k.geo_opt")
            self.assertEqual(legacy_request["package"]["inputs"][0]["relative_path"], deck.name)
            self.assertEqual(response["package_sha256"], package_sha)


    def test_lammps_package_allowlist_accepts_reaxff_and_ml_iap_and_rejects_ml_mace(self):
        from ucas_multi_engine import (
            MultiEngineValidationError, required_lammps_packages,
            validate_lammps_package_support, SUPPORTED_LAMMPS_PACKAGES,
        )
        self.assertEqual(required_lammps_packages("pair_style reaxff\n"), {"REAXFF"})
        self.assertEqual(required_lammps_packages("pair_style mliap model.mliap\n"), {"ML-IAP"})
        self.assertEqual(required_lammps_packages("pair_style eam/alloy\n"), {"MANYBODY"})
        self.assertEqual(
            SUPPORTED_LAMMPS_PACKAGES,
            {"MANYBODY", "REAXFF", "MOLECULE", "KSPACE", "EXTRA-PAIR", "ML-IAP"},
        )
        validate_lammps_package_support({"REAXFF"}, SUPPORTED_LAMMPS_PACKAGES)
        validate_lammps_package_support({"ML-IAP"}, SUPPORTED_LAMMPS_PACKAGES)
        with self.assertRaisesRegex(MultiEngineValidationError, "explicitly unsupported"):
            validate_lammps_package_support({"ML-MACE"}, SUPPORTED_LAMMPS_PACKAGES | {"ML-MACE"})
        with self.assertRaisesRegex(MultiEngineValidationError, "explicitly unsupported"):
            validate_lammps_package_support({"ML-UNKNOWN"}, SUPPORTED_LAMMPS_PACKAGES)
        with self.assertRaisesRegex(MultiEngineValidationError, "not present in the lmp_mpi -h probe"):
            validate_lammps_package_support({"REAXFF"}, {"MANYBODY", "ML-IAP"})

    def test_pipeline_response_preserves_lammps_detected_package_evidence(self):
        raw_request = {
            "engine_name": "lammps",
            "operation": "preflight",
            "invocation_id": "inv-lammps-evidence",
        }
        evidence = {
            "engine_name": "lammps",
            "module_name": "lammps/22Jul2025",
            "detected_packages": ["EXTRA-PAIR", "KSPACE", "MANYBODY", "ML-IAP", "MOLECULE", "REAXFF"],
            "supported_packages": ["EXTRA-PAIR", "KSPACE", "MANYBODY", "ML-IAP", "MOLECULE", "REAXFF"],
            "required_packages": ["MANYBODY"],
        }
        response = cli.pipeline_response(raw_request, {
            "state": "READY",
            "preflight": evidence,
            "diagnostics": [],
        })
        self.assertEqual(response["engine_name"], "lammps")
        self.assertEqual(response["preflight"]["detected_packages"], evidence["detected_packages"])
        self.assertEqual(response["preflight"]["required_packages"], ["MANYBODY"])

    def test_lammps_probe_fails_closed_when_installed_package_evidence_is_missing(self):
        from ucas_multi_engine import (
            MultiEngineValidationError, _engine_probe_script, _parse_engine_probe,
        )
        script = _engine_probe_script("lammps", "lammps/22Jul2025")
        self.assertIn("command -v lmp_mpi", script)
        self.assertIn('"$exe" -h', script)
        self.assertIn("Installed packages:", script)
        with self.assertRaisesRegex(MultiEngineValidationError, "LAMMPS package capability probe is missing"):
            _parse_engine_probe(
                "__UCAS_ENGINE_META__/public/software/lammps/bin/lmp_mpi|" + "b" * 64 + "\n",
                "lammps",
            )
        with self.assertRaisesRegex(MultiEngineValidationError, "Installed packages set"):
            _parse_engine_probe(
                "__UCAS_LAMMPS_PACKAGES_BEGIN____UCAS_LAMMPS_PACKAGES_END__\n"
                "__UCAS_ENGINE_META__/public/software/lammps/bin/lmp_mpi|" + "b" * 64 + "\n",
                "lammps",
            )

    def test_lammps_input_explicitly_fails_closed_for_ml_mace_style(self):
        from ucas_multi_engine import MultiEngineValidationError, required_lammps_packages, validate_lammps_package_support
        required = required_lammps_packages("pair_style mace\n")
        self.assertEqual(required, {"ML-MACE"})
        with self.assertRaisesRegex(MultiEngineValidationError, "explicitly unsupported"):
            validate_lammps_package_support(required, {"ML-MACE", "MANYBODY"})




if __name__ == "__main__":
    unittest.main()

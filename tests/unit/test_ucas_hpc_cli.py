from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import re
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
                }
            },
        }
        (root / "hpc-project.json").write_text(json.dumps(config), encoding="utf-8")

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
                    return CompletedProcess(command, 0, "status=RUNNING\\n", "")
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


    def make_pipeline_request(self, root: Path, operation: str = "prepare") -> dict:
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
            raw = self.make_pipeline_request(root, "prepare")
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


if __name__ == "__main__":
    unittest.main()

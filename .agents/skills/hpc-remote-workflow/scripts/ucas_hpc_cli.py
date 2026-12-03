#!/usr/bin/env python3
"""Versioned, fail-closed machine interface for the UCAS HPC workflow.

The interface intentionally delegates status synchronization to the existing
hpc_job_record.py helper. It does not yet stage files or submit jobs: the
current Skill has no machine-enforceable authorization receipt, durable
pre-submit idempotency reservation, or safe uncertain-submit reconciliation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "1.0"
BACKEND_ID = "ucas_hpc"
CLI_VERSION = "1.0.0"
JOB_ID_RE = re.compile(r"^[0-9]+(?:_[0-9]+)?$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
PARTITIONS = {"node", "fat", "gpu"}
EXIT_OK = 0
EXIT_INVALID_REQUEST = 2
EXIT_BLOCKED = 4
EXIT_UNKNOWN = 5


class RequestError(ValueError):
    """A malformed or invalid request."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_digest(package: dict[str, Any], calculation: dict[str, Any]) -> str:
    """Hash the portable manifest; machine-local paths are deliberately excluded."""
    input_rows = [
        {"artifact_ref": row["artifact_ref"], "sha256": row["sha256"].lower()}
        for row in package["inputs"]
    ]
    input_rows.sort(key=lambda row: (row["artifact_ref"], row["sha256"]))
    manifest = {
        "calculation": calculation,
        "inputs": input_rows,
        "script_sha256": package["script"]["sha256"].lower(),
        "selected_outputs": sorted(package.get("selected_outputs", [])),
    }
    return hashlib.sha256(canonical_json(manifest)).hexdigest()


def workflow_revision() -> str:
    """Return a sanitized Git revision or content fingerprint for copied Skills."""
    override = os.environ.get("UCAS_HPC_WORKFLOW_REVISION", "").strip()
    if override and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", override):
        return override
    here = Path(__file__).resolve().parent
    skill_root = here.parent
    root = skill_root.parent.parent.parent
    git_dir = root / ".git"
    if git_dir.exists():
        try:
            result = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            revision = result.stdout.strip()
            if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", revision):
                return "git:" + revision
        except (OSError, subprocess.TimeoutExpired):
            pass
    digest = hashlib.sha256()
    for name in ("SKILL.md", "scripts/ucas_hpc_cli.py", "scripts/hpc_job_record.py"):
        path = skill_root / name
        if path.is_file():
            try:
                digest.update(name.encode("utf-8"))
                digest.update(path.read_bytes())
            except OSError:
                continue
    return "content-sha256:" + digest.hexdigest()


def diagnostic(code: str, message: str, severity: str = "error") -> dict[str, str]:
    return {"code": code, "severity": severity, "message": message}


def response_base(request: dict[str, Any], state: str) -> dict[str, Any]:
    package = request.get("package") if isinstance(request.get("package"), dict) else {}
    inputs = package.get("inputs", []) if isinstance(package.get("inputs", []), list) else []
    return {
        "contract_version": CONTRACT_VERSION,
        "backend_id": BACKEND_ID,
        "interface_version": CLI_VERSION,
        "workflow_revision": workflow_revision(),
        "operation": request.get("operation", "unknown"),
        "invocation_ref": request.get("invocation_ref"),
        "pipeline": ({
            "task_ref": request.get("pipeline", {}).get("task_ref"),
            "run_ref": request.get("pipeline", {}).get("run_ref"),
        } if isinstance(request.get("pipeline"), dict) else None),
        "state": state,
        "backend_job_ref": None,
        "job_record_ref": None,
        "package_sha256": package.get("sha256"),
        "input_digests": [
            {"artifact_ref": row.get("artifact_ref"), "sha256": row.get("sha256")}
            for row in inputs if isinstance(row, dict)
        ],
        "outputs": [],
        "diagnostics": [],
        "observed_at_utc": utc_now(),
    }


def validate_request_envelope(request: dict[str, Any]) -> None:
    if not isinstance(request, dict):
        raise RequestError("The request root must be a JSON object.")
    if request.get("contract_version") != CONTRACT_VERSION:
        raise RequestError(f"contract_version must be {CONTRACT_VERSION!r}.")
    if request.get("backend_id") != BACKEND_ID:
        raise RequestError(f"backend_id must be {BACKEND_ID!r}.")
    operation = request.get("operation")
    if operation not in {"capabilities", "preflight", "prepare", "submit", "status", "reconcile", "collect"}:
        raise RequestError("operation is missing or unsupported by contract version 1.0.")


def validate_file_entry(row: Any, label: str) -> tuple[dict[str, str], Path]:
    if not isinstance(row, dict):
        raise RequestError(f"{label} must be a JSON object.")
    artifact_ref = row.get("artifact_ref")
    local_path = row.get("local_path")
    digest = row.get("sha256")
    if not isinstance(artifact_ref, str) or not artifact_ref.strip():
        raise RequestError(f"{label}.artifact_ref must be a non-empty string.")
    if not isinstance(local_path, str) or not local_path.strip():
        raise RequestError(f"{label}.local_path must be a non-empty local path.")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest.lower()):
        raise RequestError(f"{label}.sha256 must be a 64-character SHA-256 hex digest.")
    try:
        path = Path(local_path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise RequestError(f"{label}.local_path does not exist or is inaccessible.") from exc
    if not path.is_file():
        raise RequestError(f"{label}.local_path must refer to a regular file.")
    return {"artifact_ref": artifact_ref, "sha256": digest.lower()}, path


def validate_preflight(request: dict[str, Any]) -> dict[str, Any]:
    pipeline = request.get("pipeline")
    if not isinstance(pipeline, dict) or not all(
        isinstance(pipeline.get(k), str) and pipeline[k].strip()
        for k in ("task_ref", "run_ref")
    ):
        raise RequestError("pipeline.task_ref and pipeline.run_ref are required.")
    invocation_ref = request.get("invocation_ref")
    if not isinstance(invocation_ref, str) or not invocation_ref.strip() or len(invocation_ref) > 200:
        raise RequestError("invocation_ref must be a stable non-empty string (max 200 chars).")

    package = request.get("package")
    calculation = request.get("calculation")
    if not isinstance(package, dict) or not isinstance(calculation, dict):
        raise RequestError("package and calculation objects are required.")
    if not isinstance(calculation.get("operation"), str) or not calculation["operation"].strip():
        raise RequestError("calculation.operation is required.")
    profile = calculation.get("resource_profile")
    if not isinstance(profile, dict):
        raise RequestError("calculation.resource_profile must be an object.")
    partition = profile.get("partition")
    if partition not in PARTITIONS:
        raise RequestError("resource_profile.partition must be one of node, fat, or gpu.")
    for field in ("nodes", "ntasks", "cpus_per_task"):
        value = profile.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise RequestError(f"resource_profile.{field} must be a positive integer.")
    for field in ("memory", "walltime"):
        value = profile.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RequestError(f"resource_profile.{field} must be a non-empty string.")
    selected = package.get("selected_outputs", [])
    if not isinstance(selected, list) or any(not isinstance(x, str) or not x.strip() for x in selected):
        raise RequestError("package.selected_outputs must be an array of non-empty strings.")

    input_entries = package.get("inputs")
    if not isinstance(input_entries, list) or not input_entries:
        raise RequestError("package.inputs must contain at least one immutable input reference.")
    seen_refs: set[str] = set()
    portable_inputs: list[dict[str, str]] = []
    for index, entry in enumerate(input_entries):
        portable, path = validate_file_entry(entry, f"package.inputs[{index}]")
        if portable["artifact_ref"] in seen_refs:
            raise RequestError(f"Duplicate artifact_ref: {portable['artifact_ref']}")
        seen_refs.add(portable["artifact_ref"])
        actual = sha256_file(path)
        if actual != portable["sha256"]:
            raise RequestError(f"SHA-256 mismatch for artifact {portable['artifact_ref']}.")
        portable_inputs.append(portable)

    portable_script, script_path = validate_file_entry(package.get("script"), "package.script")
    script_bytes = script_path.read_bytes()
    if script_bytes.startswith(b"\xef\xbb\xbf"):
        raise RequestError("The Slurm script must be UTF-8 without a BOM.")
    try:
        script_text = script_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RequestError("The Slurm script must be valid UTF-8.") from exc
    if "\r" in script_text:
        raise RequestError("The Slurm script must use LF-only line endings.")
    lines = script_text.splitlines()
    if not lines or not lines[0].startswith("#!"):
        raise RequestError("The complete Slurm script must declare its interpreter on line 1.")
    directives = [line for line in lines if line.startswith("#SBATCH")]
    if not directives:
        raise RequestError("The script is not a complete Slurm script: no #SBATCH directive found.")
    directive_map = {
        "partition": str(profile["partition"]),
        "nodes": str(profile["nodes"]),
        "ntasks": str(profile["ntasks"]),
        "cpus-per-task": str(profile["cpus_per_task"]),
        "mem": str(profile["memory"]),
        "time": str(profile["walltime"]),
    }
    for option, expected in directive_map.items():
        matches = []
        for line in directives:
            match = re.search(r"(?:^|\s)--" + re.escape(option) + r"(?:=|\s+)([^\s]+)", line)
            if match:
                matches.append(match.group(1).strip(chr(34) + chr(39)))
        if len(matches) != 1:
            raise RequestError(f"The complete Slurm script must declare exactly one #SBATCH --{option} directive.")
        if matches[0] != expected:
            raise RequestError(f"The script #SBATCH --{option} value does not match calculation.resource_profile.")
    if "gres" in profile:
        matches = []
        for line in directives:
            match = re.search(r"(?:^|\s)--gres(?:=|\s+)([^\s]+)", line)
            if match:
                matches.append(match.group(1).strip(chr(34) + chr(39)))
        if len(matches) != 1 or matches[0] != str(profile["gres"]):
            raise RequestError("The script #SBATCH --gres value does not match calculation.resource_profile.gres.")
    if re.search(r"@@[A-Z0-9_]+@@", script_text):
        raise RequestError("The script contains unresolved @@PLACEHOLDER@@ tokens.")
    interpreter = lines[0].lower()
    if "bash" in interpreter:
        shell_name = "bash"
    elif interpreter.startswith("#!/bin/sh") or interpreter.startswith("#!/usr/bin/env sh"):
        shell_name = "sh"
    else:
        raise RequestError("Only explicit bash or sh interpreter declarations are supported by this preflight.")
    syntax_warning = None
    shell_path = shutil.which(shell_name)
    if shell_path:
        syntax = subprocess.run([shell_path, "-n", str(script_path)], capture_output=True,
                                 text=True, timeout=15, check=False)
        if syntax.returncode != 0:
            detail = (syntax.stderr or syntax.stdout or "shell syntax check failed").strip()
            print(f"Slurm shell syntax check failed: {detail}", file=sys.stderr)
            raise RequestError("The supplied Slurm script failed the local shell syntax check; inspect stderr for details.")
    else:
        syntax_warning = "LOCAL_SHELL_SYNTAX_CHECK_UNAVAILABLE"
    if sha256_file(script_path) != portable_script["sha256"]:
        raise RequestError("SHA-256 mismatch for the Slurm script.")
    if portable_script["artifact_ref"] in seen_refs:
        raise RequestError("The script artifact_ref must not duplicate an input artifact_ref.")

    expected_package_digest = package.get("sha256")
    if not isinstance(expected_package_digest, str) or not SHA256_RE.fullmatch(expected_package_digest.lower()):
        raise RequestError("package.sha256 must be a 64-character SHA-256 hex digest.")
    digest_package = dict(package)
    digest_package["inputs"] = portable_inputs
    digest_package["script"] = portable_script
    calculated = package_digest(digest_package, calculation)
    if calculated != expected_package_digest.lower():
        raise RequestError("package.sha256 does not match the canonical immutable package manifest.")

    return {
        "package_sha256": calculated,
        "input_digests": portable_inputs,
        "script_sha256": portable_script["sha256"],
        "files_verified": len(portable_inputs) + 1,
        "syntax_warning": syntax_warning,
    }


def capabilities(_: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base({"operation": "capabilities"}, "READY")
    response["capabilities"] = {
        "capabilities": {"supported": True, "side_effects": "none"},
        "preflight": {"supported": True, "side_effects": "local_read_only", "validates": [
            "explicit file references and SHA-256", "complete supplied Slurm script envelope",
            "resource-profile shape", "canonical package digest binding"
        ]},
        "status": {"supported": True, "side_effects": "read_only_scheduler_query", "uses": "existing hpc_job_record.py ledger"},
        "reconcile": {"supported": True, "scope": "known_job_id_only", "never_resubmits": True},
        "prepare": {"supported": False, "blocker": "REMOTE_STAGING_NOT_IMPLEMENTED"},
        "submit": {"supported": False, "blocker": "SAFE_SUBMISSION_NOT_IMPLEMENTED"},
        "collect": {"supported": False, "blocker": "RESULT_COLLECTION_API_NOT_IMPLEMENTED"},
    }
    return response, EXIT_OK


def preflight(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    try:
        audit = validate_preflight(request)
    except RequestError as exc:
        response["diagnostics"].append(diagnostic("PREFLIGHT_VALIDATION_FAILED", str(exc)))
        return response, EXIT_BLOCKED
    except OSError:
        response["diagnostics"].append(diagnostic(
            "PREFLIGHT_FILE_UNAVAILABLE",
            "A referenced local file could not be read; local paths are intentionally omitted from the machine response.",
        ))
        return response, EXIT_BLOCKED
    response["state"] = "VALIDATED"
    response["package_sha256"] = audit["package_sha256"]
    response["input_digests"] = audit["input_digests"]
    response["script_sha256"] = audit["script_sha256"]
    response["files_verified"] = audit["files_verified"]
    if audit.get("syntax_warning"):
        response["diagnostics"].append(diagnostic(
            audit["syntax_warning"],
            "No local bash/sh executable was available; shell syntax was not checked. Native Windows acceptance must verify the supplied script with the declared shell before staging.",
            "warning",
        ))
    response["diagnostics"].append(diagnostic(
        "LOCAL_PACKAGE_VALIDATED",
        "All explicitly listed local files match their SHA-256 digests and the supplied script directives match the declared profile; no connection, staging, or submission was performed.",
        "info",
    ))
    response["diagnostics"].append(diagnostic(
        "LIVE_RESOURCE_CHECK_NOT_PERFORMED",
        "The caller must supply a resource profile already selected under UCAS rules. This local preflight does not query current partition availability or account ACLs.",
        "warning",
    ))
    return response, EXIT_OK


def record_helper() -> Path:
    return Path(__file__).resolve().with_name("hpc_job_record.py")


def valid_runtime(request: dict[str, Any]) -> tuple[Path, str]:
    runtime = request.get("runtime")
    if not isinstance(runtime, dict):
        raise RequestError("runtime.project_root is required for job status operations.")
    project_root = runtime.get("project_root")
    if not isinstance(project_root, str) or not project_root.strip():
        raise RequestError("runtime.project_root is required for job status operations.")
    try:
        root = Path(project_root).expanduser().resolve(strict=True)
    except OSError as exc:
        raise RequestError("runtime.project_root does not exist or is inaccessible.") from exc
    if not root.is_dir():
        raise RequestError("runtime.project_root must be a directory.")
    alias = runtime.get("connection_alias", "hpc")
    if not isinstance(alias, str) or not ALIAS_RE.fullmatch(alias):
        raise RequestError("runtime.connection_alias contains unsupported characters.")
    return root, alias


def map_record_state(record: dict[str, Any]) -> str:
    status = str(record.get("status", "UNKNOWN")).upper()
    scheduler = str(record.get("slurm", {}).get("state", "UNKNOWN")).upper().split()[0].split("+")[0]
    application_ok = record.get("application", {}).get("normal_termination")
    if status == "PASS":
        return "COMPLETED"
    if status == "FAIL":
        return "FAILED"
    if status == "AWAITING_APPLICATION_CHECK":
        return "AWAITING_VALIDATION"
    if scheduler in {"PENDING", "RUNNING", "SUSPENDED"}:
        return "PENDING" if scheduler == "PENDING" else "RUNNING"
    if scheduler == "COMPLETED" and application_ok is not True:
        return "AWAITING_VALIDATION"
    if scheduler in {"FAILED", "TIMEOUT", "OUT_OF_MEMORY", "CANCELLED", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE"}:
        return "FAILED"
    if scheduler == "SUBMITTED":
        return "SUBMITTED"
    return "UNKNOWN"


def job_id_from(request: dict[str, Any]) -> str:
    job = request.get("job")
    job_id = job.get("job_id") if isinstance(job, dict) else None
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise RequestError("job.job_id must be a known numeric Slurm Job ID for this operation.")
    return job_id


def query_existing_job(request: dict[str, Any], *, reconciliation: bool) -> tuple[dict[str, Any], int]:
    response = response_base(request, "UNKNOWN")
    try:
        job_id = job_id_from(request)
        root, alias = valid_runtime(request)
    except (OSError, RequestError) as exc:
        message = str(exc) if isinstance(exc, RequestError) else "The local job-record workspace is inaccessible."
        response["diagnostics"].append(diagnostic("JOB_REFERENCE_INVALID", message))
        return response, EXIT_BLOCKED

    helper = record_helper()
    if not helper.is_file():
        response["state"] = "BLOCKED"
        response["diagnostics"].append(diagnostic("JOB_RECORD_HELPER_MISSING", "The existing UCAS job-record helper is not installed beside the CLI."))
        return response, EXIT_BLOCKED

    sync_cmd = [sys.executable, str(helper), "sync", "--project-root", str(root),
                "--job-id", job_id, "--connection-alias", alias]
    try:
        sync = subprocess.run(sync_cmd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        response["diagnostics"].append(diagnostic("SCHEDULER_QUERY_UNCERTAIN", f"Existing job-record synchronization did not complete: {type(exc).__name__}."))
        if reconciliation:
            response["diagnostics"].append(diagnostic("NO_RESUBMISSION_ATTEMPTED", "Reconciliation is read-only; no submission was retried.", "info"))
        return response, EXIT_UNKNOWN
    if sync.returncode != 0:
        detail = (sync.stderr or sync.stdout or "No diagnostic from the existing helper.").strip()
        if detail:
            print(f"Existing UCAS status helper: {detail}", file=sys.stderr)
        response["diagnostics"].append(diagnostic(
            "SCHEDULER_QUERY_UNAVAILABLE",
            "The existing UCAS status helper could not refresh this job. Inspect stderr locally; the response does not expose machine-local paths.",
        ))
        if reconciliation:
            response["diagnostics"].append(diagnostic("NO_RESUBMISSION_ATTEMPTED", "Reconciliation is read-only; no submission was retried.", "info"))
        return response, EXIT_UNKNOWN

    show_cmd = [sys.executable, str(helper), "show", "--project-root", str(root), "--job-id", job_id]
    try:
        show = subprocess.run(show_cmd, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        response["diagnostics"].append(diagnostic("JOB_RECORD_READ_FAILED", f"The existing job record could not be read: {type(exc).__name__}."))
        return response, EXIT_UNKNOWN
    if show.returncode != 0:
        response["diagnostics"].append(diagnostic("JOB_RECORD_NOT_FOUND", "No matching UCAS job record was found; the CLI did not create a new ledger."))
        return response, EXIT_UNKNOWN
    try:
        record = json.loads(show.stdout)
    except json.JSONDecodeError:
        response["diagnostics"].append(diagnostic("JOB_RECORD_INVALID", "The existing job-record helper returned invalid JSON."))
        return response, EXIT_UNKNOWN

    response["state"] = map_record_state(record)
    response["backend_job_ref"] = {"kind": "ucas_slurm_job", "value": job_id}
    response["job_record_ref"] = f"ucas-hpc-job-record:{job_id}"
    response["slurm"] = {
        "state": record.get("slurm", {}).get("state"),
        "elapsed": record.get("slurm", {}).get("elapsed"),
        "exit_code": record.get("slurm", {}).get("exit_code"),
    }
    stored_inputs = record.get("inputs", [])
    if isinstance(stored_inputs, list):
        response["input_digests"] = [
            {"artifact_ref": f"ucas-existing-job-input:{index + 1}", "sha256": row.get("sha256")}
            for index, row in enumerate(stored_inputs)
            if isinstance(row, dict) and isinstance(row.get("sha256"), str)
        ]
    stored_script = record.get("job_script")
    if isinstance(stored_script, dict) and isinstance(stored_script.get("sha256"), str):
        response["input_digests"].append({"artifact_ref": "ucas-existing-job-script", "sha256": stored_script["sha256"]})
    if not record.get("package_sha256"):
        response["diagnostics"].append(diagnostic(
            "LEGACY_RECORD_HAS_NO_PACKAGE_DIGEST",
            "This existing job record predates package-level digest binding; file digests are returned individually and no aggregate package digest is inferred.",
            "warning",
        ))
    else:
        response["package_sha256"] = record["package_sha256"]
    if reconciliation:
        response["diagnostics"].append(diagnostic(
            "KNOWN_JOB_RECONCILED",
            "Scheduler state was refreshed through the existing UCAS job record. This operation never submits or resubmits work.",
            "info",
        ))
    return response, EXIT_OK


def reconcile(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    job = request.get("job")
    if not isinstance(job, dict) or not job.get("job_id"):
        response = response_base(request, "SUBMISSION_UNKNOWN")
        response["diagnostics"].append(diagnostic(
            "INVOCATION_LOOKUP_NOT_AVAILABLE",
            "The current UCAS ledger is keyed by Slurm Job ID and does not persist invocation_ref before submission. No safe lookup by invocation_ref is available; the CLI did not query or submit by guess and will never resubmit.",
        ))
        response["diagnostics"].append(diagnostic(
            "NO_RESUBMISSION_ATTEMPTED",
            "A human/operator must resolve the exact scheduler job reference through the existing UCAS procedure before further action.",
            "info",
        ))
        return response, EXIT_UNKNOWN
    return query_existing_job(request, reconciliation=True)


def blocked_operation(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    operation = request.get("operation")
    response = response_base(request, "BLOCKED")
    if operation == "prepare":
        code = "REMOTE_STAGING_NOT_IMPLEMENTED"
        message = "The current Skill documents SCP staging but has no reusable machine-callable staging helper. The CLI will not invent a second transfer workflow."
    elif operation == "submit":
        auth = request.get("authorization")
        package_sha = request.get("package", {}).get("sha256") if isinstance(request.get("package"), dict) else None
        valid_auth = (
            isinstance(auth, dict)
            and auth.get("decision") == "APPROVED"
            and auth.get("operation") == "submit"
            and isinstance(auth.get("reference"), str) and bool(auth.get("reference").strip())
            and auth.get("package_sha256") == package_sha
            and isinstance(package_sha, str) and bool(SHA256_RE.fullmatch(package_sha.lower()))
        )
        if not valid_auth:
            code = "AUTHORIZATION_BINDING_INVALID"
            message = "Submission requires an explicit APPROVED authorization reference bound to operation=submit and the exact package SHA-256. No scheduler command was run."
        else:
            code = "SAFE_SUBMISSION_NOT_IMPLEMENTED"
            message = (
                "The current UCAS workflow has no machine-enforceable user-authorization receipt, durable pre-submit idempotency reservation, "
                "or safe invocation_ref-to-job reconciliation. The existing job record is created only after sbatch returns. "
                "Submission is therefore fail-closed even with a digest-bound authorization assertion."
            )
    else:  # collect
        code = "RESULT_COLLECTION_API_NOT_IMPLEMENTED"
        message = "The Skill documents selective SCP retrieval and SHA-256 checks but has no reusable machine-callable collection helper. No files were downloaded."
    response["diagnostics"].append(diagnostic(code, message))
    return response, EXIT_BLOCKED


def execute(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    validate_request_envelope(request)
    operation = request["operation"]
    if operation == "capabilities":
        return capabilities(request)
    if operation == "preflight":
        return preflight(request)
    if operation == "status":
        return query_existing_job(request, reconciliation=False)
    if operation == "reconcile":
        return reconcile(request)
    return blocked_operation(request)


def load_request(raw_path: str) -> dict[str, Any]:
    raw = sys.stdin.read() if raw_path == "-" else Path(raw_path).expanduser().read_text(encoding="utf-8")
    request = json.loads(raw)
    if not isinstance(request, dict):
        raise RequestError("The request root must be a JSON object.")
    return request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, help="UTF-8 JSON request file, or '-' to read stdin")
    args = parser.parse_args(argv)
    try:
        request = load_request(args.request)
        response, code = execute(request)
    except (OSError, json.JSONDecodeError, RequestError, TypeError) as exc:
        request = {}
        response = response_base(request, "BLOCKED")
        message = str(exc) if isinstance(exc, (json.JSONDecodeError, RequestError)) else "The request file could not be read."
        response["diagnostics"].append(diagnostic("INVALID_REQUEST", message))
        code = EXIT_INVALID_REQUEST
    except Exception as exc:  # keep the process boundary machine-readable
        request = {}
        response = response_base(request, "BLOCKED")
        response["diagnostics"].append(diagnostic("INTERNAL_INTERFACE_ERROR", type(exc).__name__))
        code = EXIT_UNKNOWN
    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
    if response.get("diagnostics"):
        first = response["diagnostics"][0]
        print(f"{first.get('code')}: {first.get('message')}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

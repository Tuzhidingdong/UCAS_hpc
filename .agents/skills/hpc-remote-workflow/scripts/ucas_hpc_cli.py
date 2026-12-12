#!/usr/bin/env python3
"""Versioned direct callable interface for the native UCAS HPC workflow.

UCAS owns its resource profiles, Slurm rendering, staging, submission,
job-record lifecycle, reconciliation and selective result retrieval.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ucas_multi_engine import (
    MultiEngineValidationError, preflight_engine, resolve_engine_module,
    validate_engine_name, validate_input_engine,
)

CONTRACT_VERSION = "1.0"
BACKEND_ID = "ucas_hpc"
CLI_VERSION = "1.1.0"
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
    """Fingerprint the installed UCAS Skill, never the host workspace repository."""
    override = os.environ.get("UCAS_HPC_WORKFLOW_REVISION", "").strip()
    if override and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", override):
        return override
    here = Path(__file__).resolve().parent
    skill_root = here.parent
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



def pipeline_package_digest(package: dict[str, Any]) -> str:
    """Match Computation--pipeline package_identity() without workstation paths."""
    inputs = package.get("inputs")
    dependencies = package.get("dependencies", [])
    if not isinstance(inputs, list) or not inputs or not isinstance(dependencies, list):
        raise RequestError("Pipeline package requires non-empty inputs and an optional dependencies array.")
    manifest = {
        "calculation_operation": str(package.get("calculation_operation") or ""),
        "resource_profile": str(package.get("resource_profile") or ""),
        "requested_outputs": sorted(str(item) for item in package.get("requested_outputs", [])),
        "inputs": [
            {key: item.get(key) for key in ("artifact_id", "sha256", "format_id", "role")}
            for item in inputs if isinstance(item, dict)
        ],
        "dependencies": [
            {key: item.get(key) for key in ("reference", "sha256", "format_id", "role", "name")}
            for item in dependencies if isinstance(item, dict)
        ],
    }
    if not manifest["calculation_operation"] or not manifest["resource_profile"]:
        raise RequestError("Pipeline package must declare calculation_operation and resource_profile.")
    if len(manifest["inputs"]) != len(inputs) or len(manifest["dependencies"]) != len(dependencies):
        raise RequestError("Pipeline package inputs/dependencies must contain only objects.")
    for row in manifest["inputs"] + manifest["dependencies"]:
        if not isinstance(row.get("sha256"), str) or not SHA256_RE.fullmatch(row["sha256"]):
            raise RequestError("Every Pipeline input/dependency must carry a lowercase SHA-256.")
    return hashlib.sha256(canonical_json(manifest)).hexdigest()


def _pipeline_file_reference(row: dict[str, Any], *, default_role: str, dependency: bool) -> dict[str, Any]:
    local_path = row.get("local_path")
    if not isinstance(local_path, str) or not local_path.strip():
        raise RequestError("Pipeline package file is missing its same-workstation local_path.")
    name = row.get("name") or Path(local_path).name
    reference = row.get("reference") if dependency else row.get("artifact_id")
    reference = reference or row.get("artifact_id") or row.get("reference") or ("sha256:" + str(row.get("sha256", "")))
    return {
        "artifact_ref": str(reference),
        "local_path": local_path,
        "sha256": row.get("sha256"),
        "relative_path": name,
        "role": ("dependency" if dependency else (row.get("role") or default_role)),
        "format_id": row.get("format_id") or "",
    }


def _pipeline_package_sha(request: dict[str, Any]) -> Any:
    package = request.get("package")
    nested_digest = package.get("package_sha256") if isinstance(package, dict) else None
    envelope_digest = request.get("package_sha256")
    if nested_digest is not None and envelope_digest is not None and nested_digest != envelope_digest:
        raise RequestError("envelope package_sha256 differs from package.package_sha256")
    return nested_digest or envelope_digest


def normalize_pipeline_request(raw: dict[str, Any], cli_operation: str | None = None) -> dict[str, Any]:
    """Adapt the shared Pipeline process envelope to the UCAS-owned v1 lifecycle."""
    if raw.get("contract_id") != "pipeline-hpc-call" or raw.get("contract_version") != "1.0.0":
        raise RequestError("Unsupported Pipeline native callable contract identifier/version.")
    if raw.get("backend_id") != "ucas":
        raise RequestError("Pipeline native callable backend_id must be 'ucas'.")
    operation = raw.get("operation")
    if cli_operation and operation and cli_operation != operation:
        raise RequestError("The CLI operation argument does not match the operation in the request.")
    operation = cli_operation or operation
    raw_package = raw.get("package")
    calculation_operation = raw_package.get("calculation_operation") if isinstance(raw_package, dict) else None
    try:
        engine_name = validate_engine_name(
            raw.get("engine_name"), calculation_operation,
            required=(operation == "validate_input" or isinstance(raw_package, dict)),
        )
    except MultiEngineValidationError as exc:
        raise RequestError(str(exc)) from exc
    allowed = {"capabilities", "preflight", "validate_input", "prepare", "submit", "status", "reconcile", "collect"}
    if operation not in allowed:
        raise RequestError("Pipeline native callable operation is missing or unsupported.")
    invocation = raw.get("invocation_id")
    idempotency = raw.get("idempotency_key")
    pipeline_ref = raw.get("pipeline_reference")
    if not isinstance(invocation, str) or not invocation.strip() or not isinstance(idempotency, str) or not idempotency.strip():
        raise RequestError("Pipeline invocation_id and idempotency_key are required.")
    if not isinstance(pipeline_ref, dict):
        raise RequestError("Pipeline pipeline_reference must be an object.")
    task_ref = pipeline_ref.get("task_id") or pipeline_ref.get("task_ref") or "capabilities"
    run_ref = pipeline_ref.get("workflow_run_id") or pipeline_ref.get("project_run_id") or pipeline_ref.get("run_ref") or "pipeline-run"
    request: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "backend_id": BACKEND_ID,
        "operation": operation,
        "invocation_ref": invocation,
        "idempotency_key": idempotency,
        "pipeline": {"task_ref": str(task_ref), "run_ref": str(run_ref)},
        "_pipeline_contract": True,
        "_pipeline_original": raw,
    }
    if engine_name:
        request["engine_name"] = engine_name
    package = raw.get("package")
    if isinstance(package, dict):
        calculated = pipeline_package_digest(package)
        supplied = _pipeline_package_sha(raw)
        if supplied is not None and supplied != calculated:
            raise RequestError("Pipeline package_sha256 differs from the canonical immutable package identity.")
        package_id = str(package.get("package_id") or ("pkg-" + calculated[:24]))
        operation_name = str(package.get("calculation_operation") or "")
        profile_id = str(package.get("resource_profile") or "")
        internal_inputs = []
        for index, item in enumerate(package.get("inputs", [])):
            if not isinstance(item, dict):
                raise RequestError("Pipeline package.inputs entries must be objects.")
            default_role = "primary_input" if index == 0 else "input"
            internal_inputs.append(_pipeline_file_reference(item, default_role=default_role, dependency=False))
        internal_dependencies = []
        for item in package.get("dependencies", []):
            if not isinstance(item, dict):
                raise RequestError("Pipeline package.dependencies entries must be objects.")
            internal_dependencies.append(_pipeline_file_reference(item, default_role="dependency", dependency=True))
        internal_package: dict[str, Any] = {
            "sha256": calculated, "inputs": internal_inputs,
            "dependencies": internal_dependencies, "selected_outputs": [],
            "package_id": package_id,
        }
        request["calculation"] = {"operation": operation_name}
        if profile_id:
            request["calculation"]["resource_profile"] = profile_id
        request["package"] = internal_package
        request["package_sha256"] = calculated
        request["_pipeline_package"] = package

        roles = package.get("requested_outputs", [])
        if not isinstance(roles, list) or any(not isinstance(role, str) or not role.strip() for role in roles):
            raise RequestError("Pipeline package.requested_outputs must be an array of output roles.")
        if operation in {"preflight", "prepare", "submit", "collect"}:
            root, _, _ = local_connection_settings()
            resolved_id, profile, _, _ = resolve_resource_profile(root, request["calculation"])
            output_map = profile.get("output_files", {})
            if not isinstance(output_map, dict):
                raise RequestError("The local UCAS resource profile output_files mapping is invalid.")
            descriptors = []
            for role in roles:
                mapping = output_map.get(role)
                if isinstance(mapping, str):
                    mapping = {"relative_path": mapping}
                if not isinstance(mapping, dict):
                    raise RequestError(f"Requested output role {role!r} is not declared in the local UCAS resource profile.")
                descriptors.append({
                    "artifact_ref": package_id + ":output:" + role,
                    "relative_path": mapping.get("relative_path"),
                    "role": role,
                    "format_id": mapping.get("format_id", role),
                    **({"sha256": mapping["sha256"]} if mapping.get("sha256") else {}),
                })
            internal_package["selected_outputs"] = descriptors
            request["calculation"]["resource_profile"] = resolved_id
    elif operation not in {"capabilities", "preflight"}:
        raise RequestError(f"Pipeline {operation} requires a package object.")

    authorization = raw.get("authorization")
    if isinstance(authorization, dict):
        request["authorization"] = dict(authorization)
    if raw.get("prepared_reference"):
        request["prepared_reference"] = str(raw["prepared_reference"])
    job = raw.get("backend_job_reference")
    if isinstance(job, dict):
        opaque = job.get("opaque_id") or job.get("value") or job.get("job_id")
        if isinstance(opaque, str) and JOB_ID_RE.fullmatch(opaque):
            request["job"] = {"job_id": opaque}
    return request


def pipeline_response(raw_request: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    """Translate a UCAS response to Pipeline's shared callable response envelope."""
    backend_job = response.get("backend_job_ref")
    opaque = None
    if isinstance(backend_job, dict):
        opaque = backend_job.get("value") or backend_job.get("job_id") or backend_job.get("opaque_id")
    outputs = []
    for item in response.get("outputs", []):
        if not isinstance(item, dict):
            continue
        outputs.append({
            "artifact_id": str(item.get("artifact_id") or item.get("artifact_ref") or ""),
            "sha256": item.get("sha256"),
            "format_id": item.get("format_id"),
            "role": item.get("role"),
            **({"local_path": item["local_path"]} if item.get("local_path") else {}),
            **({"uri": item["uri"]} if item.get("uri") else {}),
        })
    result = {
        "contract_id": "pipeline-hpc-call",
        "contract_version": "1.0.0",
        "backend_id": "ucas",
        "operation": raw_request.get("operation"),
        "engine_name": raw_request.get("engine_name").strip().casefold() if isinstance(raw_request.get("engine_name"), str) else None,
        "invocation_id": raw_request.get("invocation_id"),
        "state": response.get("state", "BLOCKED"),
        "backend_interface_version": response.get("interface_version", CLI_VERSION),
        "backend_workflow_revision": response.get("workflow_revision", workflow_revision()),
        "package_sha256": response.get("package_sha256") or raw_request.get("package_sha256"),
        "outputs": outputs,
        "diagnostics": response.get("diagnostics", []),
    }
    if response.get("prepared_reference"):
        result["prepared_reference"] = response["prepared_reference"]
    if opaque:
        result["job_reference"] = {"opaque_id": str(opaque)}
    if response.get("capabilities"):
        result["capabilities"] = response["capabilities"]
    if response.get("validation"):
        result["validation"] = response["validation"]
    if response.get("preflight"):
        result["preflight"] = response["preflight"]
    if response.get("authorization"):
        result["authorization"] = response["authorization"]
    result["scheduler_state"] = (
        response.get("slurm", {}).get("state")
        if isinstance(response.get("slurm"), dict) else response.get("state")
    )
    result["application_state"] = (
        "passed" if response.get("state") == "COMPLETED"
        else "failed" if response.get("state") == "FAILED" else "unknown"
    )
    if response.get("state") == "COMPLETED":
        result["application_exit_code"] = 0
    elif response.get("state") == "FAILED":
        result["application_exit_code"] = -1
    return result


def pipeline_error_response(raw_request: dict[str, Any], message: str) -> dict[str, Any]:
    return {
        "contract_id": "pipeline-hpc-call",
        "contract_version": "1.0.0",
        "backend_id": "ucas",
        "operation": raw_request.get("operation"),
        "engine_name": raw_request.get("engine_name").strip().casefold() if isinstance(raw_request.get("engine_name"), str) else None,
        "invocation_id": raw_request.get("invocation_id"),
        "state": "BLOCKED",
        "backend_interface_version": CLI_VERSION,
        "backend_workflow_revision": workflow_revision(),
        "package_sha256": raw_request.get("package_sha256"),
        "outputs": [],
        "diagnostics": [diagnostic("PIPELINE_REQUEST_INVALID", message)],
    }


def response_base(request: dict[str, Any], state: str) -> dict[str, Any]:
    package = request.get("package") if isinstance(request.get("package"), dict) else {}
    input_rows = package.get("inputs", []) if isinstance(package.get("inputs", []), list) else []
    dependency_rows = package.get("dependencies", []) if isinstance(package.get("dependencies", []), list) else []
    return {
        "contract_version": CONTRACT_VERSION,
        "backend_id": BACKEND_ID,
        "interface_version": CLI_VERSION,
        "workflow_revision": workflow_revision(),
        "operation": request.get("operation", "unknown"),
        "engine_name": request.get("engine_name").strip().casefold() if isinstance(request.get("engine_name"), str) else None,
        "invocation_ref": request.get("invocation_ref"),
        "idempotency_key": request.get("idempotency_key"),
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
            for row in input_rows + dependency_rows if isinstance(row, dict)
        ],
        "outputs": [],
        "diagnostics": [],
        "observed_at_utc": utc_now(),
    }


def validate_request_envelope(request: dict[str, Any]) -> None:
    if not isinstance(request, dict):
        raise RequestError("The request root must be a JSON object.")
    if request.get("contract_id") == "pipeline-hpc-call":
        if request.get("contract_version") != "1.0.0" or request.get("backend_id") != "ucas":
            raise RequestError("Unsupported Pipeline native callable contract identifier/version/backend.")
        operation = request.get("operation")
        if operation not in {"capabilities", "preflight", "validate_input", "prepare", "submit", "status", "reconcile", "collect"}:
            raise RequestError("Pipeline native callable operation is missing or unsupported.")
        package = request.get("package")
        calculation_operation = package.get("calculation_operation") if isinstance(package, dict) else None
        try:
            validate_engine_name(
                request.get("engine_name"), calculation_operation,
                required=(operation == "validate_input" or isinstance(package, dict)),
            )
        except MultiEngineValidationError as exc:
            raise RequestError(str(exc)) from exc
        return
    if request.get("contract_version") != CONTRACT_VERSION:
        raise RequestError(f"contract_version must be {CONTRACT_VERSION!r}.")
    if request.get("backend_id") != BACKEND_ID:
        raise RequestError(f"backend_id must be {BACKEND_ID!r}.")
    operation = request.get("operation")
    if operation not in {"capabilities", "preflight", "validate_input", "prepare", "submit", "status", "reconcile", "collect"}:
        raise RequestError("operation is missing or unsupported by contract version 1.0.")
    if request.get("engine_name") is not None:
        calculation = request.get("calculation") if isinstance(request.get("calculation"), dict) else {}
        try:
            validate_engine_name(request.get("engine_name"), calculation.get("operation"), required=True)
        except MultiEngineValidationError as exc:
            raise RequestError(str(exc)) from exc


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
    supplied = Path(local_path).expanduser()
    if supplied.is_symlink():
        raise RequestError(f"{label}.local_path must not be a symbolic link.")
    try:
        path = supplied.resolve(strict=True)
    except OSError as exc:
        raise RequestError(f"{label}.local_path does not exist or is inaccessible.") from exc
    if not path.is_file():
        raise RequestError(f"{label}.local_path must refer to a regular file.")
    return {"artifact_ref": artifact_ref, "sha256": digest.lower()}, path


def validate_preflight(request: dict[str, Any]) -> dict[str, Any]:
    root, _, _ = local_connection_settings()
    audit = validate_preflight(request)
    invocation_marker = hashlib.sha256(audit["idempotency_key"].encode("utf-8")).hexdigest()[:24]
    job_name = "ucas-" + invocation_marker
    script_bytes = render_slurm_script(root, audit["profile"], job_name, invocation_marker)
    with tempfile.TemporaryDirectory(prefix="ucas-preflight-") as temporary:
        candidate = Path(temporary) / "job.slurm"
        candidate.write_bytes(script_bytes)
        shell = shutil.which("bash")
        if shell:
            check = subprocess.run([shell, "-n", str(candidate)], capture_output=True, text=True, timeout=15, check=False)
            if check.returncode != 0:
                raise RequestError("The backend-rendered UCAS Slurm template failed its local Bash syntax check.")
    return {
        **audit, "rendered_script": script_bytes,
        "script_sha256": hashlib.sha256(script_bytes).hexdigest(),
        "files_verified": len(audit["files"]),
    }


def local_connection_settings() -> tuple[Path, str, str]:
    """Resolve UCAS project/connection settings locally, never from Pipeline JSON."""
    configured_root = os.environ.get("UCAS_HPC_PROJECT_ROOT", "").strip()
    try:
        root = (
            Path(configured_root).expanduser().resolve(strict=True)
            if configured_root
            else Path(__file__).resolve().parents[4]
        )
    except OSError as exc:
        raise RequestError("The local UCAS project workspace is unavailable.") from exc
    if not root.is_dir():
        raise RequestError("The local UCAS project workspace is not a directory.")

    configured_file = os.environ.get("UCAS_HPC_CONFIG", "").strip()
    config_path = Path(configured_file).expanduser() if configured_file else root / "hpc-project.json"
    config: dict[str, Any] = {}
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RequestError("The local hpc-project.json configuration is unreadable.") from exc
        if not isinstance(config, dict):
            raise RequestError("The local hpc-project.json root must be an object.")
    elif configured_file:
        raise RequestError("UCAS_HPC_CONFIG points to a file that does not exist.")

    alias = config.get("connection_alias", "hpc")
    software = config.get("software", {})
    preferred = software.get("preferred_modules", {}) if isinstance(software, dict) else {}
    module_name = preferred.get("cp2k", "cp2k/2025.2-openmpi") if isinstance(preferred, dict) else "cp2k/2025.2-openmpi"
    if not isinstance(alias, str) or not ALIAS_RE.fullmatch(alias):
        raise RequestError("The local UCAS SSH connection alias is invalid.")
    if not isinstance(module_name, str) or not re.fullmatch(r"[A-Za-z0-9_./:+-]{1,128}", module_name):
        raise RequestError("The local configured CP2K module identifier is invalid.")
    return root, alias, module_name



def run_ssh(alias: str, script: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    """Run one fixed-shape remote Bash script; never build a shell command from a request string."""
    remote_command = "bash -lc " + shlex.quote(script)
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", alias, remote_command],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )



def input_package_digest(package: dict[str, Any], calculation: dict[str, Any]) -> str:
    """Digest the portable CP2K input manifest; local machine paths are excluded."""
    rows = []
    for row in list(package.get("inputs", [])) + list(package.get("dependencies", [])):
        rows.append({
            "artifact_ref": row["artifact_ref"],
            "sha256": row["sha256"].lower(),
            "relative_path": row["relative_path"],
            "role": row["role"],
            "format_id": row.get("format_id"),
        })
    rows.sort(key=lambda row: (row["artifact_ref"], row["relative_path"]))
    manifest = {
        "calculation": calculation,
        "inputs": rows,
        "selected_outputs": sorted(package.get("selected_outputs", [])),
    }
    return hashlib.sha256(canonical_json(manifest)).hexdigest()



def validate_cp2k_input_manifest(request: dict[str, Any]) -> dict[str, Any]:
    pipeline = request.get("pipeline")
    if not isinstance(pipeline, dict) or not all(
        isinstance(pipeline.get(key), str) and pipeline[key].strip()
        for key in ("task_ref", "run_ref")
    ):
        raise RequestError("pipeline.task_ref and pipeline.run_ref are required.")
    invocation_ref = request.get("invocation_ref")
    if not isinstance(invocation_ref, str) or not invocation_ref.strip() or len(invocation_ref) > 200:
        raise RequestError("invocation_ref must be a stable non-empty string (max 200 chars).")
    calculation = request.get("calculation")
    package = request.get("package")
    if not isinstance(calculation, dict) or not isinstance(package, dict):
        raise RequestError("calculation and package objects are required.")
    operation = calculation.get("operation")
    if not isinstance(operation, str) or not operation.lower().startswith("cp2k."):
        raise RequestError("validate_input currently supports UCAS CP2K operations only.")
    inputs = package.get("inputs")
    dependencies = package.get("dependencies", [])
    if not isinstance(inputs, list) or not inputs:
        raise RequestError("package.inputs must contain the primary CP2K input file.")
    if not isinstance(dependencies, list):
        raise RequestError("package.dependencies must be an array when supplied.")
    rows = inputs + dependencies
    normalized = []
    seen_refs = set()
    seen_paths = set()
    primary_count = 0
    for index, row in enumerate(rows):
        portable, local_path = validate_file_entry(row, f"package file[{index}]")
        if portable["artifact_ref"] in seen_refs:
            raise RequestError("Duplicate artifact_ref values are not allowed.")
        seen_refs.add(portable["artifact_ref"])
        actual = sha256_file(local_path)
        if actual != portable["sha256"]:
            raise RequestError(f"SHA-256 mismatch for artifact {portable['artifact_ref']}.")
        role = row.get("role", "primary_input" if index == 0 else "dependency")
        if not isinstance(role, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", role):
            raise RequestError(f"package file[{index}].role is invalid.")
        relative_path = row.get("relative_path", local_path.name)
        if not isinstance(relative_path, str) or not relative_path or len(relative_path) > 512:
            raise RequestError(f"package file[{index}].relative_path is invalid.")
        if "\\" in relative_path or ":" in relative_path or any(ord(ch) < 32 for ch in relative_path):
            raise RequestError(f"package file[{index}].relative_path must use safe POSIX path syntax.")
        parts = relative_path.split("/")
        rel = PurePosixPath(relative_path)
        if rel.is_absolute() or any(part in {"", ".", ".."} for part in parts) or any(part.startswith("-") for part in parts):
            raise RequestError(f"package file[{index}].relative_path must be a safe relative path without traversal.")
        relative_path = rel.as_posix()
        if relative_path in seen_paths:
            raise RequestError("Two package files resolve to the same relative_path.")
        seen_paths.add(relative_path)
        if role == "primary_input":
            primary_count += 1
        normalized.append({
            **portable,
            "local_path": local_path,
            "relative_path": relative_path,
            "role": role,
            "format_id": row.get("format_id"),
        })
    if primary_count != 1:
        raise RequestError("Exactly one package file must have role=primary_input.")
    selected = package.get("selected_outputs", [])
    if not isinstance(selected, list) or any(not isinstance(item, str) or not item.strip() for item in selected):
        raise RequestError("package.selected_outputs must be an array of non-empty output roles or names.")
    expected = package.get("sha256")
    if not isinstance(expected, str) or not SHA256_RE.fullmatch(expected.lower()):
        raise RequestError("package.sha256 must be a 64-character SHA-256 hex digest.")
    # Keep the request's inputs/dependencies grouping out of the digest: the portable
    # manifest is sorted by artifact reference and is independent of JSON array layout.
    digest_package = {"inputs": normalized, "selected_outputs": selected}
    pipeline_package = request.get("_pipeline_package")
    calculated = pipeline_package_digest(pipeline_package) if isinstance(pipeline_package, dict) else input_package_digest(digest_package, calculation)
    if calculated != expected.lower():
        raise RequestError("package.sha256 does not match the canonical CP2K input package digest.")
    primary = next(row for row in normalized if row["role"] == "primary_input")
    return {
        "package_sha256": calculated,
        "input_digests": [{"artifact_ref": row["artifact_ref"], "sha256": row["sha256"]} for row in normalized],
        "files": normalized,
        "primary_relative_path": primary["relative_path"],
    }



def validate_input(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Run UCAS-local CP2K --check in a private temporary workspace and always clean it."""
    response = response_base(request, "BLOCKED")
    workdir = None
    alias = None
    try:
        root, alias, module_name = local_connection_settings()
        manifest = validate_cp2k_input_manifest(request)
    except RequestError as exc:
        response["diagnostics"].append(diagnostic("INPUT_MANIFEST_INVALID", str(exc)))
        return response, EXIT_BLOCKED
    except OSError:
        response["diagnostics"].append(diagnostic("INPUT_FILE_UNAVAILABLE", "A referenced local input/dependency file could not be read; local paths are not returned."))
        return response, EXIT_BLOCKED

    validation: dict[str, Any] = {
        "cp2k_check_status": "not_run",
        "staged_file_count": len(manifest["files"]),
    }
    # An owner-marked random path can be cleaned safely after an interrupted SSH response.
    cleanup_token = uuid.uuid4().hex
    workdir_name = ".ucas-hpc-validate-" + cleanup_token
    failure_code = None
    failure_message = None
    try:
        setup = "\n".join([
            "set -euo pipefail",
            "source /etc/profile.d/modules.sh",
            "module use /public/env/modules/apps",
            "module use /public/env/modules/tools",
            "module load " + shlex.quote(module_name),
        ])
        initialize_script = setup + "\n" + "\n".join([
            'work_dir="$HOME/' + workdir_name + '"',
            'mkdir -m 700 -- "$work_dir"',
            'printf "%s" ' + shlex.quote(cleanup_token) + ' > "$work_dir/.ucas-owner"',
            'printf "__UCAS_WORKDIR__%s\n" "$work_dir"',
            'exe="$(command -v cp2k.psmp)"',
            'version_out="$("$exe" --version 2>&1)"',
            'exe_sha="$(sha256sum -- "$exe" | awk \'{print $1}\')"',
            'printf "%s\n" "__UCAS_CP2K_VERSION_BEGIN__"',
            'printf "%s\n" "$version_out"',
            'printf "%s\n" "__UCAS_CP2K_VERSION_END__"',
            'printf "__UCAS_CP2K_META__%s|%s\n" "$exe" "$exe_sha"',
        ])
        initialized = run_ssh(alias, initialize_script, timeout=90)
        init_output = initialized.stdout or ""
        work_match = re.search(r"^__UCAS_WORKDIR__(.+)$", init_output, re.M)
        if work_match:
            candidate = work_match.group(1).strip()
            parsed_workdir = PurePosixPath(candidate)
            if (parsed_workdir.is_absolute()
                    and parsed_workdir.name == workdir_name
                    and ".." not in parsed_workdir.parts):
                workdir = candidate
        if initialized.returncode != 0:
            failure_code = "UCAS_CP2K_ENVIRONMENT_UNAVAILABLE"
            failure_message = "UCAS could not load the configured CP2K module or identify cp2k.psmp."
        else:
            meta_match = re.search(r"^__UCAS_CP2K_META__([^\t|]+)\|([0-9a-f]{64})$", init_output, re.M)
            version_match = re.search(
                r"__UCAS_CP2K_VERSION_BEGIN__\s*(.*?)\s*__UCAS_CP2K_VERSION_END__",
                init_output,
                re.S,
            )
            if meta_match:
                executable_path, executable_sha = meta_match.groups()
                validation["cp2k_executable_path"] = executable_path
                validation["cp2k_executable_sha256"] = executable_sha
            version_evidence = version_match.group(1).strip() if version_match else ""
            validation["cp2k_version_evidence"] = version_evidence[:4000]
            parsed_version = re.search(r"CP2K\s+version\s+([0-9][A-Za-z0-9_.+-]*)", version_evidence, re.I)
            validation["cp2k_version"] = parsed_version.group(1) if parsed_version else None
            if not meta_match or not workdir or not version_evidence:
                failure_code = "UCAS_CP2K_ENVIRONMENT_EVIDENCE_INCOMPLETE"
                failure_message = "The loaded UCAS CP2K environment did not return complete version, executable-integrity and temporary-workspace evidence."
            else:
                parents = sorted({
                    str(PurePosixPath(workdir) / str(PurePosixPath(row["relative_path"]).parent))
                    for row in manifest["files"]
                })
                mkdir_script = "set -euo pipefail\n" + "\n".join(
                    "mkdir -p -- " + shlex.quote(path) for path in parents
                )
                made = run_ssh(alias, mkdir_script, timeout=30)
                if made.returncode != 0:
                    failure_code = "INPUT_STAGING_FAILED"
                    failure_message = "UCAS could not create the private temporary input directories."
                else:
                    for row in manifest["files"]:
                        remote_path = str(PurePosixPath(workdir) / row["relative_path"])
                        target = alias + ":" + shlex.quote(remote_path)
                        copied = subprocess.run(
                            ["scp", "-q", "--", str(row["local_path"]), target],
                            capture_output=True,
                            text=True,
                            timeout=120,
                            check=False,
                        )
                        if copied.returncode != 0:
                            failure_code = "INPUT_STAGING_FAILED"
                            failure_message = "An explicitly listed input/dependency could not be staged to the temporary UCAS workspace."
                            break
                    if failure_code is None:
                        verify_and_check = setup + "\n" + "cd -- " + shlex.quote(workdir) + "\n"
                        for index, row in enumerate(manifest["files"]):
                            remote_path = str(PurePosixPath(workdir) / row["relative_path"])
                            verify_and_check += "\n".join([
                                'actual="$(sha256sum -- ' + shlex.quote(remote_path) + " | awk '{print $1}')\"",
                                'printf "__UCAS_INPUT_HASH_' + str(index) + '__%s\n" "$actual"',
                                '[ "$actual" = ' + shlex.quote(row["sha256"]) + " ] || exit 44",
                            ]) + "\n"
                        verify_and_check += (
                            'printf "%s\n" "__UCAS_CP2K_CHECK_BEGIN__"\n'
                            "cp2k.psmp --check " + shlex.quote(manifest["primary_relative_path"]) + "\n"
                        )
                        checked = run_ssh(alias, verify_and_check, timeout=180)
                        check_output = ((checked.stdout or "") + (checked.stderr or "")).strip()
                        validation["cp2k_check_output"] = check_output[-12000:]
                        hash_mismatch = False
                        for index, row in enumerate(manifest["files"]):
                            marker = f"__UCAS_INPUT_HASH_{index}__"
                            found = re.search(r"^" + re.escape(marker) + r"([0-9a-f]{64})$", checked.stdout or "", re.M)
                            if not found or found.group(1) != row["sha256"]:
                                hash_mismatch = True
                        if hash_mismatch:
                            failure_code = "REMOTE_INPUT_DIGEST_MISMATCH"
                            failure_message = "A staged UCAS input/dependency digest did not match its immutable local declaration."
                        elif checked.returncode != 0:
                            validation["cp2k_check_status"] = "failed"
                            failure_code = "CP2K_CHECK_FAILED"
                            failure_message = "The UCAS CP2K executable rejected the input during its read-only --check operation."
                        else:
                            validation["cp2k_check_status"] = "passed"
                            response["state"] = "VALIDATED"
                            response["package_sha256"] = manifest["package_sha256"]
                            response["input_digests"] = manifest["input_digests"]
                            response["validation"] = validation
    except subprocess.TimeoutExpired:
        failure_code = "UCAS_VALIDATION_TIMEOUT"
        failure_message = "The UCAS read-only validation command exceeded its bounded timeout; no submission was attempted."
    except OSError:
        failure_code = "UCAS_VALIDATION_TRANSPORT_FAILED"
        failure_message = "The local SSH/SCP process could not be started; no private paths or transport details are returned."
    finally:
        if alias:
            try:
                cleanup_script = "\n".join([
                    "set -euo pipefail",
                    'work_dir="$HOME/' + workdir_name + '"',
                    'if [[ ! -e "$work_dir" ]]; then exit 0; fi',
                    'if [[ -f "$work_dir/.ucas-owner" ]] && [[ "$(cat -- "$work_dir/.ucas-owner")" == '
                    + shlex.quote(cleanup_token) + ' ]]; then',
                    '  rm -rf -- "$work_dir"',
                    'else',
                    '  echo "temporary workspace ownership marker mismatch" >&2',
                    '  exit 73',
                    'fi',
                ])
                cleaned = run_ssh(alias, cleanup_script, timeout=30)
                if cleaned.returncode == 0:
                    validation["temporary_workspace_cleaned"] = True
                else:
                    validation["temporary_workspace_cleaned"] = False
                    failure_code = "TEMPORARY_WORKSPACE_CLEANUP_FAILED"
                    failure_message = "The UCAS temporary validation workspace could not be removed safely; inspect the local diagnostic channel before retrying."
            except (OSError, subprocess.TimeoutExpired):
                validation["temporary_workspace_cleaned"] = False
                failure_code = "TEMPORARY_WORKSPACE_CLEANUP_FAILED"
                failure_message = "The UCAS temporary validation workspace cleanup could not be confirmed."
    if failure_code:
        response["state"] = "BLOCKED"
        if validation.get("cp2k_check_status") == "passed":
            response["validation"] = validation
        response["diagnostics"].append(diagnostic(failure_code, failure_message or "UCAS validation did not complete."))
        return response, EXIT_BLOCKED
    if response["state"] == "VALIDATED":
        response["validation"] = validation
        response["diagnostics"].append(diagnostic(
            "CP2K_INPUT_VALIDATED",
            "UCAS CP2K --check passed after remote SHA-256 verification. The private temporary workspace was removed; no job record or Slurm submission was created.",
            "info",
        ))
        return response, EXIT_OK
    response["diagnostics"].append(diagnostic("UCAS_VALIDATION_INCOMPLETE", "UCAS input validation did not produce a successful check receipt."))
    return response, EXIT_BLOCKED



def load_local_project_config(root: Path) -> dict[str, Any]:
    configured = os.environ.get("UCAS_HPC_CONFIG", "").strip()
    path = Path(configured).expanduser() if configured else root / "hpc-project.json"
    if not path.is_file():
        raise RequestError("A local hpc-project.json with a backend-owned resource_profiles mapping is required.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RequestError("The local hpc-project.json configuration is unreadable.") from exc
    if not isinstance(value, dict):
        raise RequestError("The local hpc-project.json root must be an object.")
    return value


def safe_relative_path(value: Any, label: str, *, allow_job_placeholder: bool = False) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise RequestError(f"{label} must be a non-empty relative POSIX path (max 512 characters).")
    if "\\" in value or ":" in value or any(ord(ch) < 32 for ch in value):
        raise RequestError(f"{label} must use safe relative POSIX path syntax.")
    if not allow_job_placeholder and "%j" in value:
        raise RequestError(f"{label} may not contain Slurm substitutions.")
    parts = value.split("/")
    pure = PurePosixPath(value)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in parts) or any(part.startswith("-") for part in parts):
        raise RequestError(f"{label} must not contain absolute paths, traversal, or option-like components.")
    return pure.as_posix()


def validate_identity(request: dict[str, Any]) -> tuple[str, str, dict[str, str]]:
    pipeline = request.get("pipeline")
    if not isinstance(pipeline, dict) or not all(
        isinstance(pipeline.get(key), str) and pipeline[key].strip()
        for key in ("task_ref", "run_ref")
    ):
        raise RequestError("pipeline.task_ref and pipeline.run_ref are required.")
    invocation_ref = request.get("invocation_ref")
    idempotency_key = request.get("idempotency_key")
    if not isinstance(invocation_ref, str) or not invocation_ref.strip() or len(invocation_ref) > 200:
        raise RequestError("invocation_ref must be a stable non-empty string (max 200 characters).")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
        raise RequestError("idempotency_key must be a stable non-empty string (max 200 characters).")
    return invocation_ref, idempotency_key, {
        "task_ref": pipeline["task_ref"], "run_ref": pipeline["run_ref"]
    }


def resolve_resource_profile(root: Path, calculation: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any], str]:
    profile_id = calculation.get("resource_profile")
    if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", profile_id):
        raise RequestError("calculation.resource_profile must be a backend-owned profile identifier string.")
    config = load_local_project_config(root)
    profiles = config.get("resource_profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get(profile_id), dict):
        raise RequestError(f"resource_profile {profile_id!r} is not defined in the local UCAS hpc-project.json.")
    profile = dict(profiles[profile_id])
    software_name = profile.get("software", "cp2k")
    if not isinstance(software_name, str) or software_name.lower() != "cp2k":
        raise RequestError("This callable Slurm renderer currently supports CP2K profiles only.")
    partition = profile.get("partition")
    if partition not in PARTITIONS:
        raise RequestError("The local resource profile has an unsupported Slurm partition.")
    for field, maximum in (("nodes", 64), ("ntasks", 100000), ("cpus_per_task", 256)):
        value = profile.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
            raise RequestError(f"The local resource profile field {field} must be an integer in 1..{maximum}.")
    memory = profile.get("memory")
    if not isinstance(memory, str) or not re.fullmatch(r"[1-9][0-9]*(?:K|M|G|T)?", memory, re.I):
        raise RequestError("The local resource profile memory value is invalid.")
    walltime = profile.get("walltime")
    if not isinstance(walltime, str) or not re.fullmatch(r"(?:(?:[0-9]+)-)?(?:[0-9]|[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", walltime):
        raise RequestError("The local resource profile walltime must use Slurm D-HH:MM:SS or HH:MM:SS syntax.")
    slurm = config.get("slurm", {})
    account = profile.get("account", slurm.get("account") if isinstance(slurm, dict) else None)
    if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", account):
        raise RequestError("The local UCAS Slurm account is missing or invalid.")
    qos = profile.get("qos", "")
    if qos and (not isinstance(qos, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", qos)):
        raise RequestError("The local resource profile QoS value is invalid.")
    gres = profile.get("gres", "")
    if gres and (not isinstance(gres, str) or not re.fullmatch(r"[A-Za-z0-9_:.,=-]{1,128}", gres)):
        raise RequestError("The local resource profile GRES value is invalid.")
    template_name = profile.get("template", "cp2k-2025.2-openmpi.slurm")
    if template_name != "cp2k-2025.2-openmpi.slurm":
        raise RequestError("Only the repository-owned cp2k-2025.2-openmpi.slurm template is currently supported.")
    profile.update({"account": account, "qos": qos, "gres": gres, "template": template_name})
    module_name = profile.get("module")
    if not module_name:
        software = config.get("software", {})
        preferred = software.get("preferred_modules", {}) if isinstance(software, dict) else {}
        module_name = preferred.get("cp2k", "cp2k/2025.2-openmpi") if isinstance(preferred, dict) else "cp2k/2025.2-openmpi"
    if not isinstance(module_name, str) or not re.fullmatch(r"[A-Za-z0-9_./:+-]{1,128}", module_name):
        raise RequestError("The local CP2K module identifier is invalid.")
    if module_name != "cp2k/2025.2-openmpi":
        raise RequestError("The selected CP2K module does not match the repository-owned 2025.2 Slurm template.")
    output_files = profile.get("output_files", {})
    if output_files and not isinstance(output_files, dict):
        raise RequestError("The local resource profile output_files mapping is invalid.")
    return profile_id, profile, config, module_name


def validate_callable_package(request: dict[str, Any], root: Path) -> dict[str, Any]:
    invocation_ref, idempotency_key, pipeline = validate_identity(request)
    calculation = request.get("calculation")
    package = request.get("package")
    if not isinstance(calculation, dict) or not isinstance(package, dict):
        raise RequestError("calculation and package objects are required.")
    operation = calculation.get("operation")
    if not isinstance(operation, str) or not re.fullmatch(r"cp2k\.[a-z][a-z0-9_.-]{0,63}", operation, re.I):
        raise RequestError("The callable CP2K calculation operation must use the cp2k.<operation> form.")
    profile_id, profile, config, module_name = resolve_resource_profile(root, calculation)
    entries = package.get("inputs")
    dependencies = package.get("dependencies", [])
    if not isinstance(entries, list) or not entries:
        raise RequestError("package.inputs must contain at least one immutable input file.")
    if not isinstance(dependencies, list):
        raise RequestError("package.dependencies must be an array.")
    rows = entries + dependencies
    files = []
    refs: set[str] = set()
    relative_paths: set[str] = set()
    primary_count = 0
    for index, row in enumerate(rows):
        portable, local_path = validate_file_entry(row, f"package file[{index}]")
        if portable["artifact_ref"] in refs:
            raise RequestError("Duplicate package artifact_ref values are not allowed.")
        refs.add(portable["artifact_ref"])
        if sha256_file(local_path) != portable["sha256"]:
            raise RequestError(f"SHA-256 mismatch for artifact {portable['artifact_ref']}.")
        role = row.get("role", "primary_input" if index == 0 else "dependency")
        if not isinstance(role, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", role):
            raise RequestError(f"package file[{index}].role is invalid.")
        relative = safe_relative_path(row.get("relative_path", local_path.name), f"package file[{index}].relative_path")
        if relative in relative_paths:
            raise RequestError("Two package files resolve to the same remote relative_path.")
        relative_paths.add(relative)
        if role == "primary_input":
            primary_count += 1
        files.append({
            **portable, "local_path": local_path, "relative_path": relative,
            "role": role, "format_id": row.get("format_id"),
            "size_bytes": local_path.stat().st_size,
        })
    if primary_count != 1:
        raise RequestError("Exactly one package file must have role=primary_input.")
    selected = package.get("selected_outputs")
    if not isinstance(selected, list) or not selected:
        raise RequestError("package.selected_outputs must declare at least one output file.")
    outputs = []
    output_refs: set[str] = set()
    output_paths: set[str] = set()
    for index, row in enumerate(selected):
        if not isinstance(row, dict):
            raise RequestError(f"package.selected_outputs[{index}] must be an output descriptor object.")
        artifact_ref = row.get("artifact_ref")
        role = row.get("role")
        format_id = row.get("format_id", "")
        if not isinstance(artifact_ref, str) or not artifact_ref.strip() or artifact_ref in output_refs:
            raise RequestError("Every selected output requires a unique non-empty artifact_ref.")
        if not isinstance(role, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", role):
            raise RequestError("Every selected output requires a valid role.")
        if not isinstance(format_id, str) or len(format_id) > 128:
            raise RequestError("Selected output format_id must be a string of at most 128 characters.")
        relative = safe_relative_path(row.get("relative_path"), f"package.selected_outputs[{index}].relative_path", allow_job_placeholder=True)
        if relative in output_paths or relative in relative_paths:
            raise RequestError("Selected output paths must be unique and must not collide with input paths.")
        output_refs.add(artifact_ref)
        output_paths.add(relative)
        digest = row.get("sha256")
        if digest is not None and (not isinstance(digest, str) or not SHA256_RE.fullmatch(digest)):
            raise RequestError("An optional selected-output sha256 must be 64 lowercase hexadecimal characters.")
        outputs.append({
            "artifact_ref": artifact_ref, "relative_path": relative,
            "role": role, "format_id": format_id,
            **({"sha256": digest} if digest else {}),
        })
    if sum(1 for row in outputs if row["role"] == "cp2k_output") != 1:
        raise RequestError("Exactly one selected output must have role=cp2k_output for the CP2K template.")
    expected = package.get("sha256")
    if not isinstance(expected, str) or not SHA256_RE.fullmatch(expected):
        raise RequestError("package.sha256 must be a 64-character lowercase SHA-256 digest.")
    portable_rows = [{
        "artifact_ref": row["artifact_ref"], "sha256": row["sha256"],
        "relative_path": row["relative_path"], "role": row["role"],
        "format_id": row.get("format_id", ""),
    } for row in files]
    portable_rows.sort(key=lambda row: (row["artifact_ref"], row["relative_path"]))
    portable_outputs = sorted(outputs, key=lambda row: (row["artifact_ref"], row["relative_path"]))
    manifest = {
        "calculation_operation": operation,
        "resource_profile": profile_id,
        "inputs": portable_rows,
        "selected_outputs": portable_outputs,
    }
    pipeline_package = request.get("_pipeline_package")
    calculated = pipeline_package_digest(pipeline_package) if isinstance(pipeline_package, dict) else hashlib.sha256(canonical_json(manifest)).hexdigest()
    if calculated != expected:
        raise RequestError("package.sha256 does not match the canonical immutable package manifest.")
    primary = next(row for row in files if row["role"] == "primary_input")
    cp2k_output = next(row for row in outputs if row["role"] == "cp2k_output")
    return {
        "invocation_ref": invocation_ref, "idempotency_key": idempotency_key,
        "pipeline": pipeline, "calculation_operation": operation,
        "package_sha256": calculated, "resource_profile_id": profile_id,
        "profile": profile, "config": config, "module_name": module_name,
        "files": files, "input_digests": [
            {"artifact_ref": row["artifact_ref"], "sha256": row["sha256"]} for row in files
        ],
        "outputs": outputs, "primary_relative_path": primary["relative_path"],
        "primary_input": primary, "cp2k_output_relative_path": cp2k_output["relative_path"],
    }


def render_slurm_script(root: Path, profile: dict[str, Any], job_name: str, invocation_marker: str) -> bytes:
    skill_root = Path(__file__).resolve().parent.parent
    template = skill_root / "templates" / "slurm" / profile["template"]
    try:
        script = template.read_text(encoding="utf-8")
    except OSError as exc:
        raise RequestError("The repository-owned UCAS Slurm template is unavailable.") from exc
    if "\r" in script or script.startswith("\ufeff"):
        raise RequestError("The repository-owned Slurm template must use UTF-8 without BOM and LF line endings.")
    values = {
        "partition": profile["partition"], "account": profile["account"],
        "nodes": str(profile["nodes"]), "ntasks": str(profile["ntasks"]),
        "cpus-per-task": str(profile["cpus_per_task"]),
        "mem": profile["memory"], "time": profile["walltime"],
        "job-name": job_name,
    }
    for option, value in values.items():
        pattern = re.compile(r"(?m)^#SBATCH[ \t]+--" + re.escape(option) + r"(?:=|[ \t]+)[^\n]*$")
        script, count = pattern.subn("#SBATCH --" + option + "=" + value, script)
        if count != 1:
            raise RequestError(f"The UCAS template must contain exactly one #SBATCH --{option} directive.")
    comment_line = "#SBATCH --comment=" + invocation_marker
    if re.search(r"(?m)^#SBATCH[ \t]+--comment(?:=|[ \t]+)", script):
        script = re.sub(r"(?m)^#SBATCH[ \t]+--comment(?:=|[ \t]+)[^\n]*$", comment_line, script, count=1)
    else:
        script = re.sub(r"(?m)^#SBATCH --job-name=[^\n]*$", lambda match: match.group(0) + "\n" + comment_line, script, count=1)
    for option, value in (("qos", profile.get("qos", "")), ("gres", profile.get("gres", ""))):
        pattern = re.compile(r"(?m)^#SBATCH[ \t]+--" + option + r"(?:=|[ \t]+)[^\n]*$")
        if value:
            if pattern.search(script):
                script, count = pattern.subn("#SBATCH --" + option + "=" + value, script, count=1)
                if count != 1:
                    raise RequestError(f"The UCAS template has an ambiguous --{option} directive.")
            else:
                script = re.sub(r"(?m)^#SBATCH --comment=[^\n]*$", lambda match: match.group(0) + "\n#SBATCH --" + option + "=" + value, script, count=1)
        elif pattern.search(script):
            script = pattern.sub("", script, count=1)
    if not script.startswith("#!/usr/bin/env bash\n") and not script.startswith("#!/bin/bash\n"):
        raise RequestError("The configured UCAS CP2K Slurm template must use Bash.")
    return script.encode("utf-8")


def remote_project_directory(config: dict[str, Any]) -> str:
    project = config.get("project", {})
    storage = config.get("storage", {})
    base = project.get("remote_directory") if isinstance(project, dict) else None
    allowed_root = storage.get("remote_project_root") if isinstance(storage, dict) else None
    if not isinstance(base, str) or not isinstance(allowed_root, str):
        raise RequestError("The local UCAS project config must define project.remote_directory and storage.remote_project_root.")
    path = PurePosixPath(base)
    root = PurePosixPath(allowed_root)
    if not path.is_absolute() or not root.is_absolute() or ".." in path.parts or ".." in root.parts:
        raise RequestError("The local UCAS remote project directory must be an absolute path under the configured storage root.")
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise RequestError("The local UCAS project.remote_directory must remain inside storage.remote_project_root.") from exc
    if any(ord(ch) < 32 for ch in base):
        raise RequestError("The local UCAS remote project directory contains control characters.")
    return path.as_posix()


def ledger_api():
    helper = record_helper()
    spec = importlib.util.spec_from_file_location("ucas_hpc_job_record_api", helper)
    if spec is None or spec.loader is None:
        raise RequestError("The existing UCAS hpc_job_record.py helper cannot be loaded.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepared_reference(idempotency_key: str) -> str:
    return "ucas-prepared:" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:24]


def response_for_record(request: dict[str, Any], record: dict[str, Any], state: str | None = None) -> dict[str, Any]:
    response = response_base(request, state or str(record.get("state", "UNKNOWN")))
    response["package_sha256"] = record.get("package_sha256")
    response["prepared_reference"] = prepared_reference(str(record.get("idempotency_key", "")))
    if record.get("job_id"):
        response["backend_job_ref"] = {"kind": "ucas_slurm_job", "value": str(record["job_id"])}
        response["job_record_ref"] = "ucas-hpc-job-record:" + str(record["job_id"])
    response["input_digests"] = [
        {"artifact_ref": item.get("artifact_ref"), "sha256": item.get("sha256")}
        for item in record.get("inputs", []) if isinstance(item, dict)
    ]
    return response


def remote_file_digest(alias: str, remote_path: str) -> tuple[str | None, str | None]:
    quoted = shlex.quote(remote_path)
    script = "\n".join([
        "set -euo pipefail",
        "file=" + quoted,
        'if [[ -L "$file" ]]; then echo SYMLINK; exit 73; fi',
        'if [[ ! -f "$file" ]]; then echo MISSING; exit 0; fi',
        'sha256sum -- "$file" | awk \'{print $1}\'',
    ])
    result = run_ssh(alias, script, timeout=45)
    if result.returncode != 0:
        return None, "REMOTE_FILE_CHECK_FAILED"
    value = (result.stdout or "").strip().splitlines()
    if not value or value[-1] == "MISSING":
        return None, None
    if value[-1] == "SYMLINK":
        return None, "REMOTE_FILE_IS_SYMLINK"
    return value[-1], None


def ensure_remote_workspace(alias: str, remote_dir: str, owner_token: str) -> bool:
    marker = str(PurePosixPath(remote_dir) / ".ucas-owner")
    parent = str(PurePosixPath(remote_dir).parent)
    script = "\n".join([
        "set -euo pipefail",
        "mkdir -p -- " + shlex.quote(parent),
        "work=" + shlex.quote(remote_dir),
        "marker=" + shlex.quote(marker),
        'if [[ -e "$work" ]]; then',
        '  [[ -d "$work" && ! -L "$work" && -f "$marker" && ! -L "$marker" ]] || exit 73',
        '  [[ "$(cat -- "$marker")" == ' + shlex.quote(owner_token) + ' ]] || exit 73',
        "else",
        '  mkdir -m 700 -- "$work"',
        '  printf "%s" ' + shlex.quote(owner_token) + ' > "$marker"',
        '  chmod 600 -- "$marker"',
        "fi",
    ])
    result = run_ssh(alias, script, timeout=45)
    return result.returncode == 0


def stage_one_file(alias: str, remote_dir: str, relative_path: str, local_path: Path, expected_sha: str) -> None:
    remote_path = str(PurePosixPath(remote_dir) / relative_path)
    parent = str(PurePosixPath(remote_path).parent)
    made = run_ssh(alias, "set -euo pipefail\nmkdir -p -- " + shlex.quote(parent), timeout=30)
    if made.returncode != 0:
        raise RequestError("UCAS could not create a directory inside the reserved staging workspace.")
    actual, error = remote_file_digest(alias, remote_path)
    if error:
        raise RequestError("UCAS could not safely inspect a staged file.")
    if actual is not None:
        if actual == expected_sha:
            return
        raise RequestError("An existing staged file has different bytes; refusing to overwrite it.")
    target = alias + ":" + shlex.quote(remote_path)
    copied = subprocess.run(
        ["scp", "-q", "--", str(local_path), target],
        capture_output=True, text=True, timeout=180, check=False,
    )
    if copied.returncode != 0:
        raise RequestError("An explicitly listed input or generated Slurm script could not be staged.")
    actual, error = remote_file_digest(alias, remote_path)
    if error or actual != expected_sha:
        raise RequestError("A staged file failed its remote SHA-256 verification.")


def verify_prepared_remote_workspace(alias: str, audit: dict[str, Any], record: dict[str, Any]) -> None:
    """Re-hash the exact prepared workspace immediately before submit/collect."""
    remote = record.get("remote")
    if not isinstance(remote, dict):
        raise RequestError("The UCAS prepared reservation has no remote workspace binding.")
    remote_dir = remote.get("directory")
    owner_token = remote.get("workspace_token")
    key = hashlib.sha256(audit["idempotency_key"].encode("utf-8")).hexdigest()
    expected_dir = str(PurePosixPath(remote_project_directory(audit["config"])) / "jobs" / key[:32])
    expected_job_name = "ucas-" + key[:24]
    if remote_dir != expected_dir or remote.get("job_name") != expected_job_name:
        raise RequestError("The prepared workspace does not match the deterministic UCAS invocation binding.")
    if not isinstance(owner_token, str) or not re.fullmatch(r"[0-9a-f]{64}", owner_token):
        raise RequestError("The prepared workspace ownership token is invalid.")
    marker_sha, marker_error = remote_file_digest(alias, str(PurePosixPath(remote_dir) / ".ucas-owner"))
    if marker_error or marker_sha != hashlib.sha256(owner_token.encode("utf-8")).hexdigest():
        raise RequestError("The remote workspace ownership marker is missing or has changed.")
    stored_inputs = record.get("inputs")
    if not isinstance(stored_inputs, list) or len(stored_inputs) != len(audit["files"]):
        raise RequestError("The prepared UCAS input manifest no longer matches the immutable package.")
    expected_by_ref = {item["artifact_ref"]: item for item in audit["files"]}
    for stored in stored_inputs:
        if not isinstance(stored, dict):
            raise RequestError("The prepared UCAS input record is invalid.")
        expected = expected_by_ref.get(stored.get("artifact_ref"))
        if not expected or stored.get("sha256") != expected["sha256"] or stored.get("relative_path") != expected["relative_path"]:
            raise RequestError("The durable UCAS input record differs from the immutable package manifest.")
        remote_path = str(PurePosixPath(remote_dir) / safe_relative_path(expected["relative_path"], "input relative_path"))
        actual, error = remote_file_digest(alias, remote_path)
        if error or actual != expected["sha256"]:
            raise RequestError("A prepared remote input no longer matches the immutable package SHA-256.")
    expected_script_sha = audit["script_sha256"]
    if record.get("generated_script_sha256") != expected_script_sha:
        raise RequestError("The generated UCAS Slurm script no longer matches the backend-rendered template.")
    actual_script, script_error = remote_file_digest(alias, str(PurePosixPath(remote_dir) / "job.slurm"))
    if script_error or actual_script != expected_script_sha:
        raise RequestError("The staged UCAS Slurm script is missing or its SHA-256 changed.")

def record_for_preparation(root: Path, audit: dict[str, Any], request: dict[str, Any], remote_dir: str,
                           job_name: str, owner_token: str, script_sha: str, script_size: int) -> dict[str, Any]:
    ledger = ledger_api()
    profile = audit["profile"]
    primary = dict(ledger.file_info(str(audit["primary_input"]["local_path"]), root))
    primary.update({"artifact_ref": audit["primary_input"]["artifact_ref"], "role": "primary_input",
                    "relative_path": audit["primary_input"]["relative_path"]})
    input_rows = []
    for item in audit["files"]:
        row = dict(ledger.file_info(str(item["local_path"]), root))
        row.update({"artifact_ref": item["artifact_ref"], "role": item["role"],
                    "relative_path": item["relative_path"]})
        input_rows.append(row)
    script_row = {
        "path": "generated://ucas_hpc/" + job_name + "/job.slurm",
        "project_relative_path": None, "size_bytes": script_size, "sha256": script_sha,
    }
    return {
        "schema_version": 1, "record_kind": "callable_invocation", "job_id": None,
        "invocation_ref": audit["invocation_ref"], "idempotency_key": audit["idempotency_key"],
        "package_sha256": audit["package_sha256"], "calculation_operation": audit["calculation_operation"],
        "resource_profile_id": audit["resource_profile_id"], "state": "PREPARING",
        "status": "PREPARING", "purpose": "production", "software": "CP2K",
        "module": audit["module_name"], "workload_class": audit["calculation_operation"],
        "project_root": str(root), "primary_input": primary, "inputs": input_rows,
        "job_script": script_row, "generated_script_sha256": script_sha,
        "selected_outputs": audit["outputs"],
        "remote": {"connection_alias": audit["alias"], "directory": remote_dir,
                   "workspace_token": owner_token, "job_name": job_name},
        "slurm": {
            "account": profile["account"], "partition": profile["partition"], "qos": profile.get("qos") or None,
            "nodes": profile["nodes"], "ntasks": profile["ntasks"], "cpus_per_task": profile["cpus_per_task"],
            "memory_requested": profile["memory"], "time_limit": profile["walltime"], "gres": profile.get("gres") or None,
            "state": "UNKNOWN", "node_list": None, "elapsed": None, "max_rss": None, "max_rss_scope": None,
            "memory_peak_job_gib": None, "memory_peak_source": None, "exit_code": None,
        },
        "application": {"normal_termination": None, "success_marker": "PROGRAM ENDED AT",
                        "observed_marker": None, "stdout": None, "stderr": None, "diagnosis": None},
        "results": [], "notes": [],
    }


def validate_preflight(request: dict[str, Any]) -> dict[str, Any]:
    root, _, _ = local_connection_settings()
    audit = validate_callable_package(request, root)
    invocation_marker = hashlib.sha256(audit["idempotency_key"].encode("utf-8")).hexdigest()[:24]
    job_name = "ucas-" + invocation_marker
    script_bytes = render_slurm_script(root, audit["profile"], job_name, invocation_marker)
    with tempfile.NamedTemporaryFile(prefix="ucas-preflight-", suffix=".slurm", delete=True) as stream:
        stream.write(script_bytes)
        stream.flush()
        shell = shutil.which("bash")
        if shell:
            check = subprocess.run([shell, "-n", stream.name], capture_output=True, text=True, timeout=15, check=False)
            if check.returncode != 0:
                raise RequestError("The backend-rendered UCAS Slurm template failed its local Bash syntax check.")
    return {
        **audit, "rendered_script": script_bytes,
        "script_sha256": hashlib.sha256(script_bytes).hexdigest(),
        "files_verified": len(audit["files"]),
    }


def pipeline_engine_preflight(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    engine = request.get("engine_name")
    package = request.get("_pipeline_package")
    try:
        if engine not in {"orca", "lammps"} or not isinstance(package, dict):
            raise RequestError("Engine-specific preflight requires a supported engine_name and immutable package.")
        root, alias, _ = local_connection_settings()
        module_name = resolve_engine_module(root, engine)
        audit = preflight_engine(engine, package, request.get("package_sha256"), module_name, alias, run_ssh)
        response["state"] = "READY"
        response["package_sha256"] = audit["package_sha256"]
        response["preflight"] = audit
        response["diagnostics"].append(diagnostic(
            "ENGINE_PREFLIGHT_PASSED",
            f"UCAS {engine} module/executable identity and immutable input package checks passed; no files were staged and no job was submitted.",
            "info",
        ))
        return response, EXIT_OK
    except (RequestError, MultiEngineValidationError) as exc:
        response["diagnostics"].append(diagnostic("ENGINE_PREFLIGHT_FAILED", str(exc)))
        return response, EXIT_BLOCKED
    except (OSError, subprocess.TimeoutExpired):
        response["diagnostics"].append(diagnostic(
            "ENGINE_PREFLIGHT_TRANSPORT_FAILED",
            "UCAS engine package/module capability probing did not complete; refusing to assume support.",
        ))
        return response, EXIT_BLOCKED


def pipeline_engine_validate_input(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    engine = request.get("engine_name")
    package = request.get("_pipeline_package")
    try:
        if engine not in {"orca", "lammps"} or not isinstance(package, dict):
            raise RequestError("Engine-specific validate_input requires a supported engine_name and immutable package.")
        root, alias, _ = local_connection_settings()
        module_name = resolve_engine_module(root, engine)
        validation = validate_input_engine(
            engine, package, request.get("package_sha256"),
            module_name, alias, run_ssh, subprocess.run,
        )
        response["state"] = "VALIDATED"
        response["package_sha256"] = validation["package_sha256"]
        response["validation"] = validation
        response["input_digests"] = validation.get("input_digests", [])
        response["diagnostics"].append(diagnostic(
            f"{engine.upper()}_INPUT_VALIDATED",
            f"UCAS {engine} input validation passed after remote digest verification and confirmed temporary-workspace cleanup; no Slurm job was created.",
            "info",
        ))
        return response, EXIT_OK
    except (RequestError, MultiEngineValidationError) as exc:
        message = str(exc)
        code = message.split(":", 1)[0] if ":" in message else "ENGINE_INPUT_INVALID"
        response["diagnostics"].append(diagnostic(code, message))
        return response, EXIT_BLOCKED
    except (OSError, subprocess.TimeoutExpired):
        response["diagnostics"].append(diagnostic(
            "UCAS_ENGINE_VALIDATION_TRANSPORT_FAILED",
            "UCAS engine validation could not complete; no scheduler submission was attempted.",
        ))
        return response, EXIT_BLOCKED


def pipeline_validate_input(raw_request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Compatibility entry point for callers that pass the shared Pipeline envelope directly."""
    request = normalize_pipeline_request(raw_request)
    if request.get("engine_name") == "cp2k":
        # CP2K continues to delegate to the established cp2k.psmp --check path.
        response, code = validate_input(request)
        package = request.get("package") if isinstance(request.get("package"), dict) else {}
        response["package_sha256"] = package.get("sha256")
        return response, code
    return pipeline_engine_validate_input(request)


def preflight(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    if request.get("_pipeline_contract") and request.get("engine_name") in {"orca", "lammps"}:
        return pipeline_engine_preflight(request)
    response = response_base(request, "BLOCKED")
    if request.get("_pipeline_contract") and not isinstance(request.get("package"), dict):
        try:
            root, _, _ = local_connection_settings()
            config = load_local_project_config(root)
            profiles = config.get("resource_profiles")
            template = Path(__file__).resolve().parent.parent / "templates" / "slurm" / "cp2k-2025.2-openmpi.slurm"
            if not isinstance(profiles, dict) or not profiles or not template.is_file():
                raise RequestError("Local UCAS resource profiles or the repository-owned CP2K template are unavailable.")
            response["state"] = "READY"
            response["diagnostics"].append(diagnostic(
                "UCAS_NATIVE_CALLABLE_READY",
                "The local UCAS callable CLI, resource profiles and repository-owned CP2K template are available. No remote command was run.",
                "info",
            ))
            return response, EXIT_OK
        except (RequestError, OSError) as exc:
            response["diagnostics"].append(diagnostic(
                "UCAS_LOCAL_CONFIGURATION_UNAVAILABLE",
                str(exc) if isinstance(exc, RequestError) else "The local UCAS configuration could not be read.",
            ))
            return response, EXIT_BLOCKED
    try:
        audit = validate_preflight(request)
    except RequestError as exc:
        response["diagnostics"].append(diagnostic("PREFLIGHT_VALIDATION_FAILED", str(exc)))
        return response, EXIT_BLOCKED
    except OSError:
        response["diagnostics"].append(diagnostic("PREFLIGHT_FILE_UNAVAILABLE", "A declared immutable input file could not be read; local paths are not returned."))
        return response, EXIT_BLOCKED
    response["state"] = "VALIDATED"
    response["package_sha256"] = audit["package_sha256"]
    response["input_digests"] = audit["input_digests"]
    response["script_sha256"] = audit["script_sha256"]
    response["resource_profile_id"] = audit["resource_profile_id"]
    response["files_verified"] = audit["files_verified"]
    response["diagnostics"].append(diagnostic(
        "UCAS_RESOURCE_PROFILE_AND_TEMPLATE_VALIDATED",
        "The backend resolved the named local UCAS resource profile, rendered its repository-owned Slurm template, and verified all explicitly declared immutable inputs. No SSH, SCP, or Slurm command was run.",
        "info",
    ))
    return response, EXIT_OK


def find_prepared_record(root: Path, request: dict[str, Any], audit: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    ledger = ledger_api()
    found = ledger.find_invocation(root, invocation_ref=audit["invocation_ref"])
    if not found:
        raise RequestError("No durable UCAS prepare reservation exists for this invocation_ref.")
    path, record = found
    for field, expected in (
        ("invocation_ref", audit["invocation_ref"]), ("idempotency_key", audit["idempotency_key"]),
        ("package_sha256", audit["package_sha256"]), ("calculation_operation", audit["calculation_operation"]),
        ("resource_profile_id", audit["resource_profile_id"]),
    ):
        if record.get(field) != expected:
            raise RequestError("The existing UCAS invocation reservation is not bound to this exact request/package.")
    supplied_prepared = request.get("prepared_reference")
    if supplied_prepared and supplied_prepared != prepared_reference(audit["idempotency_key"]):
        raise RequestError("prepared_reference does not match the exact UCAS invocation reservation.")
    return path, record


def prepare(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    try:
        root, alias, _ = local_connection_settings()
        audit = validate_preflight(request)
        audit["alias"] = alias
        base = remote_project_directory(audit["config"])
        key = hashlib.sha256(audit["idempotency_key"].encode("utf-8")).hexdigest()
        remote_dir = str(PurePosixPath(base) / "jobs" / key[:32])
        job_name = "ucas-" + key[:24]
        ledger = ledger_api()
        found = ledger.find_invocation(root, invocation_ref=audit["invocation_ref"])
        if found:
            _, record = found
            for field, expected in (
                ("idempotency_key", audit["idempotency_key"]), ("package_sha256", audit["package_sha256"]),
                ("calculation_operation", audit["calculation_operation"]), ("resource_profile_id", audit["resource_profile_id"]),
            ):
                if record.get(field) != expected:
                    raise RequestError("The invocation_ref is already reserved for a different immutable package.")
            if record.get("job_id") or record.get("state") in {"SUBMITTED", "SUBMISSION_UNKNOWN", "SUBMITTING"}:
                response.update(response_for_record(request, record, "SUBMITTED" if record.get("job_id") else "SUBMISSION_UNKNOWN"))
                response["diagnostics"].append(diagnostic("EXISTING_INVOCATION_REUSED", "The existing UCAS ledger reservation/job was reused; prepare did not create a second workspace or job.", "info"))
                return response, EXIT_OK if record.get("job_id") else EXIT_UNKNOWN
            if record.get("state") == "PREPARED":
                response.update(response_for_record(request, record, "PREPARED"))
                response["diagnostics"].append(diagnostic("PREPARED_INVOCATION_REUSED", "The existing prepared UCAS workspace was reused without restaging or overwriting files.", "info"))
                return response, EXIT_OK
            if record.get("state") != "PREPARING":
                raise RequestError("This invocation is in a terminal or unsafe state; use a new invocation_ref after operator review.")
            owner_token = record.get("remote", {}).get("workspace_token")
            if not isinstance(owner_token, str) or not re.fullmatch(r"[0-9a-f]{64}", owner_token):
                raise RequestError("The existing prepare reservation has no valid workspace ownership marker.")
        else:
            owner_token = secrets.token_hex(32)
            script_bytes = audit["rendered_script"]
            record = record_for_preparation(root, audit, request, remote_dir, job_name, owner_token,
                                            audit["script_sha256"], len(script_bytes))
            _, record, created = ledger.reserve_invocation(root, record)
            if not created:
                raise RequestError("The invocation reservation was concurrently created; re-run prepare to reconcile it safely.")
        if not ensure_remote_workspace(alias, remote_dir, owner_token):
            raise RequestError("The reserved UCAS remote workspace could not be created or its ownership marker did not match.")
        for item in audit["files"]:
            stage_one_file(alias, remote_dir, item["relative_path"], item["local_path"], item["sha256"])
        with tempfile.TemporaryDirectory(prefix="ucas-slurm-") as temporary:
            generated = Path(temporary) / "job.slurm"
            generated.write_bytes(audit["rendered_script"])
            stage_one_file(alias, remote_dir, "job.slurm", generated, audit["script_sha256"])
        _, updated = ledger.update_invocation(root, audit["invocation_ref"], {
            "state": "PREPARED", "status": "PREPARED", "remote": {
                **record.get("remote", {}), "connection_alias": alias, "directory": remote_dir,
                "workspace_token": owner_token, "job_name": job_name,
            },
            "generated_script_sha256": audit["script_sha256"],
            "slurm": {**record.get("slurm", {}), "state": "PREPARED"},
        })
        response.update(response_for_record(request, updated, "PREPARED"))
        response["script_sha256"] = audit["script_sha256"]
        response["resource_profile_id"] = audit["resource_profile_id"]
        response["diagnostics"].append(diagnostic(
            "UCAS_PACKAGE_PREPARED",
            "Only declared immutable input files and the backend-rendered Slurm template were staged into the owner-marked workspace. No sbatch command was run.",
            "info",
        ))
        return response, EXIT_OK
    except (RequestError, OSError, subprocess.TimeoutExpired, ValueError, RuntimeError) as exc:
        response["diagnostics"].append(diagnostic("PREPARE_FAILED_CLOSED", str(exc) if isinstance(exc, RequestError) else "UCAS prepare staging did not complete; no submission was attempted."))
        return response, EXIT_BLOCKED


def issue_authorization(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    if request.get("operation") != "submit":
        response["diagnostics"].append(diagnostic("AUTHORIZATION_REQUEST_INVALID", "The --authorize mode requires a submit request."))
        return response, EXIT_BLOCKED
    if not sys.stdin.isatty():
        response["diagnostics"].append(diagnostic("INTERACTIVE_OWNER_APPROVAL_REQUIRED", "Authorization credentials can only be issued from an interactive owner terminal; non-interactive calls are denied."))
        return response, EXIT_BLOCKED
    try:
        root, _, _ = local_connection_settings()
        audit = validate_callable_package(request, root)
        _, record = find_prepared_record(root, request, audit)
    except (RequestError, OSError) as exc:
        response["diagnostics"].append(diagnostic("AUTHORIZATION_BINDING_INVALID", str(exc) if isinstance(exc, RequestError) else "The local UCAS authorization context is unavailable."))
        return response, EXIT_BLOCKED
    if record.get("state") != "PREPARED" or record.get("job_id"):
        response["diagnostics"].append(diagnostic("AUTHORIZATION_REQUIRES_PREPARED_INVOCATION", "Owner approval can only be issued for the exact PREPARED invocation reservation."))
        return response, EXIT_BLOCKED
    phrase = "AUTHORIZE UCAS SUBMIT " + audit["package_sha256"] + " " + audit["calculation_operation"]
    print("Review the package and type this exact phrase to authorize one submission:", file=sys.stderr)
    print(phrase, file=sys.stderr)
    try:
        entered = input("Approval phrase: ")
    except EOFError:
        entered = ""
    if not hmac.compare_digest(entered.strip(), phrase):
        response["diagnostics"].append(diagnostic("OWNER_APPROVAL_NOT_CONFIRMED", "The exact approval phrase was not entered; no authorization credential was issued."))
        return response, EXIT_BLOCKED
    credential = secrets.token_urlsafe(32)
    authorization_ref = "ucas-owner-approval:" + uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    auth_record = {
        "authorization_ref": authorization_ref,
        "credential_sha256": hashlib.sha256(credential.encode("utf-8")).hexdigest(),
        "package_sha256": audit["package_sha256"],
        "calculation_operation": audit["calculation_operation"],
        "issued_at_utc": now.isoformat(timespec="seconds"),
        "expires_at_utc": (now + timedelta(minutes=10)).isoformat(timespec="seconds"),
        "consumed_at_utc": None,
    }
    ledger = ledger_api()
    _, updated = ledger.update_invocation(root, audit["invocation_ref"], {"authorization": auth_record})
    response.update(response_for_record(request, updated, "PREPARED"))
    response["authorization"] = {
        "authorization_ref": authorization_ref, "credential": credential,
        "package_sha256": audit["package_sha256"],
        "calculation_operation": audit["calculation_operation"],
        "expires_at_utc": auth_record["expires_at_utc"],
    }
    response["diagnostics"].append(diagnostic(
        "OWNER_APPROVAL_CREDENTIAL_ISSUED",
        "A one-time credential bound to this invocation, exact package SHA-256 and calculation_operation was issued after interactive owner confirmation. It expires in ten minutes and is returned only once.",
        "info",
    ))
    return response, EXIT_OK


def submit(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    try:
        root, alias, _ = local_connection_settings()
        audit = validate_preflight(request)
        _, record = find_prepared_record(root, request, audit)
        if record.get("job_id"):
            response.update(response_for_record(request, record, "SUBMITTED"))
            response["diagnostics"].append(diagnostic("IDEMPOTENT_SUBMIT_REUSED", "This invocation already has a bound UCAS Job ID; sbatch was not called again.", "info"))
            return response, EXIT_OK
        current_state = record.get("state")
        if current_state in {"SUBMITTING", "SUBMISSION_UNKNOWN"}:
            response.update(response_for_record(request, record, "SUBMISSION_UNKNOWN"))
            response["diagnostics"].append(diagnostic("RECONCILIATION_REQUIRED", "A previous submit may have reached Slurm. Reconcile this invocation_ref; resubmission is forbidden.", "error"))
            return response, EXIT_UNKNOWN
        if current_state != "PREPARED":
            raise RequestError("submit requires an existing PREPARED reservation in the UCAS job-record ledger.")
        authorization = request.get("authorization")
        stored = record.get("authorization")
        if not isinstance(authorization, dict) or not isinstance(stored, dict):
            raise RequestError("A one-time interactive owner authorization credential is required.")
        credential = authorization.get("credential")
        if not isinstance(credential, str) or not credential:
            raise RequestError("authorization.credential is missing.")
        binding = (
            authorization.get("authorization_ref") == stored.get("authorization_ref")
            and authorization.get("package_sha256") == audit["package_sha256"] == stored.get("package_sha256")
            and authorization.get("calculation_operation") == audit["calculation_operation"] == stored.get("calculation_operation")
            and stored.get("package_sha256") == record.get("package_sha256")
            and stored.get("calculation_operation") == record.get("calculation_operation")
            and not stored.get("consumed_at_utc")
        )
        expected_credential = stored.get("credential_sha256", "")
        actual_credential = hashlib.sha256(credential.encode("utf-8")).hexdigest()
        if not binding or not isinstance(expected_credential, str) or not hmac.compare_digest(actual_credential, expected_credential):
            raise RequestError("The owner authorization credential is absent, already consumed, or mismatched to this exact package_sha256/calculation_operation.")
        try:
            expires = datetime.fromisoformat(str(stored.get("expires_at_utc", "")).replace("Z", "+00:00"))
        except ValueError:
            raise RequestError("The owner authorization credential has an invalid expiry.")
        if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            raise RequestError("The owner authorization credential has expired.")
        remote = record.get("remote", {})
        remote_dir = remote.get("directory")
        job_name = remote.get("job_name")
        if not isinstance(remote_dir, str) or not isinstance(job_name, str) or not re.fullmatch(r"ucas-[0-9a-f]{24}", job_name):
            raise RequestError("The durable prepared job record is missing its validated remote workspace identity.")
        verify_prepared_remote_workspace(alias, audit, record)
        ledger = ledger_api()
        _, record = ledger.claim_submission(
            root, audit["invocation_ref"], audit["package_sha256"],
            audit["calculation_operation"], stored["authorization_ref"], utc_now(),
        )
        primary = safe_relative_path(audit["primary_relative_path"], "primary input")
        output = safe_relative_path(audit["cp2k_output_relative_path"], "CP2K output")
        submit_script = "\n".join([
            "set -euo pipefail",
            "cd -- " + shlex.quote(remote_dir),
            "set +e",
            'sbatch_output="$(sbatch --parsable job.slurm ' + shlex.quote(primary) + " " + shlex.quote(output) + ' 2>&1)"',
            "sbatch_rc=$?",
            "set -e",
            'printf "%s\\n" "$sbatch_output"',
            'printf "__UCAS_SBATCH_RC__%s\\n" "$sbatch_rc"',
        ])
        try:
            submitted = run_ssh(alias, submit_script, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            _, unknown = ledger.update_invocation(root, audit["invocation_ref"], {
                "state": "SUBMISSION_UNKNOWN", "status": "SUBMISSION_UNKNOWN",
                "slurm": {**record.get("slurm", {}), "state": "UNKNOWN"},
            })
            response.update(response_for_record(request, unknown, "SUBMISSION_UNKNOWN"))
            response["diagnostics"].append(diagnostic("SBATCH_RESPONSE_LOST", "The submit transport ended without a trustworthy sbatch receipt. The durable reservation is retained; reconcile by invocation_ref and do not resubmit."))
            return response, EXIT_UNKNOWN
        marker = re.search(r"(?m)^__UCAS_SBATCH_RC__([0-9]+)\s*$", submitted.stdout or "")
        if submitted.returncode != 0 or not marker:
            _, unknown = ledger.update_invocation(root, audit["invocation_ref"], {
                "state": "SUBMISSION_UNKNOWN", "status": "SUBMISSION_UNKNOWN",
                "slurm": {**record.get("slurm", {}), "state": "UNKNOWN"},
            })
            response.update(response_for_record(request, unknown, "SUBMISSION_UNKNOWN"))
            response["diagnostics"].append(diagnostic("SBATCH_RESPONSE_UNVERIFIABLE", "The SSH/sbatch boundary returned no complete, trustworthy submission receipt. Reconcile this exact invocation; no retry was attempted."))
            return response, EXIT_UNKNOWN
        if int(marker.group(1)) != 0:
            _, rejected = ledger.update_invocation(root, audit["invocation_ref"], {
                "state": "SUBMISSION_REJECTED", "status": "FAILED",
                "slurm": {**record.get("slurm", {}), "state": "UNKNOWN"},
            })
            response.update(response_for_record(request, rejected, "FAILED"))
            response["diagnostics"].append(diagnostic("SBATCH_REJECTED", "Slurm returned a confirmed non-zero sbatch status. This invocation is closed to automatic retry; inspect the local UCAS diagnostic channel and prepare a new invocation after correction."))
            return response, EXIT_BLOCKED
        output_text = (submitted.stdout or "").split(marker.group(0))[0]
        job_matches = re.findall(r"(?m)^\s*([0-9]+(?:_[0-9]+)?)(?:;[A-Za-z0-9_.-]+)?\s*$", output_text)
        if len(job_matches) != 1:
            _, unknown = ledger.update_invocation(root, audit["invocation_ref"], {
                "state": "SUBMISSION_UNKNOWN", "status": "SUBMISSION_UNKNOWN",
                "slurm": {**record.get("slurm", {}), "state": "UNKNOWN"},
            })
            response.update(response_for_record(request, unknown, "SUBMISSION_UNKNOWN"))
            response["diagnostics"].append(diagnostic("SBATCH_JOB_ID_UNPARSEABLE", "Slurm reported success but did not return one unambiguous numeric Job ID. Reconcile by the unique UCAS job name; do not resubmit."))
            return response, EXIT_UNKNOWN
        job_id = job_matches[0]
        _, submitted_record = ledger.update_invocation(root, audit["invocation_ref"], {
            "state": "SUBMITTED", "status": "SUBMITTED", "job_id": job_id,
            "slurm": {**record.get("slurm", {}), "state": "SUBMITTED"},
        })
        _, promoted = ledger.bind_invocation_job(root, audit["invocation_ref"], job_id)
        response.update(response_for_record(request, promoted, "SUBMITTED"))
        response["backend_job_ref"] = {"kind": "ucas_slurm_job", "value": job_id}
        response["job_record_ref"] = "ucas-hpc-job-record:" + job_id
        response["diagnostics"].append(diagnostic("UCAS_JOB_SUBMITTED", "Slurm returned a verified Job ID and the existing UCAS job-record ledger was atomically bound to it.", "info"))
        return response, EXIT_OK
    except (RequestError, OSError, ValueError, RuntimeError) as exc:
        response["diagnostics"].append(diagnostic("SUBMIT_BLOCKED", str(exc) if isinstance(exc, RequestError) else "The existing UCAS authorization or job-record state could not be verified. No sbatch command was run."))
        return response, EXIT_BLOCKED


def find_scheduler_job(alias: str, job_name: str) -> tuple[list[str], bool]:
    if not re.fullmatch(r"ucas-[0-9a-f]{24}", job_name):
        return [], False
    command = "\n".join([
        "set -euo pipefail",
        "name=" + shlex.quote(job_name),
        'printf "%s\\n" "__UCAS_SQUEUE_BEGIN__"',
        'squeue -h -n "$name" -o "%A|%j" || true',
        'printf "%s\\n" "__UCAS_SACCT_BEGIN__"',
        'sacct -X -n -P --name="$name" --format=JobIDRaw,JobName,State,ExitCode || true',
    ])
    try:
        result = run_ssh(alias, command, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return [], False
    if result.returncode != 0:
        return [], False
    text = result.stdout or ""
    if "__UCAS_SQUEUE_BEGIN__" not in text or "__UCAS_SACCT_BEGIN__" not in text:
        return [], False
    names: set[str] = set()
    after_squeue = text.split("__UCAS_SQUEUE_BEGIN__", 1)[1].split("__UCAS_SACCT_BEGIN__", 1)[0]
    after_sacct = text.split("__UCAS_SACCT_BEGIN__", 1)[1]
    for line in after_squeue.splitlines():
        fields = line.strip().split("|")
        if len(fields) == 2 and fields[1] == job_name and JOB_ID_RE.fullmatch(fields[0]):
            names.add(fields[0])
    for line in after_sacct.splitlines():
        fields = line.strip().split("|")
        if len(fields) >= 2 and fields[1] == job_name and JOB_ID_RE.fullmatch(fields[0]):
            names.add(fields[0])
    return sorted(names), True


def reconcile(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    job = request.get("job")
    if isinstance(job, dict) and job.get("job_id"):
        return query_existing_job(request, reconciliation=True)
    response = response_base(request, "SUBMISSION_UNKNOWN")
    invocation_ref = request.get("invocation_ref")
    if not isinstance(invocation_ref, str) or not invocation_ref.strip():
        response["diagnostics"].append(diagnostic("INVOCATION_REFERENCE_REQUIRED", "reconcile requires the exact invocation_ref or a known Slurm Job ID."))
        return response, EXIT_BLOCKED
    try:
        root, alias, _ = local_connection_settings()
        ledger = ledger_api()
        found = ledger.find_invocation(root, invocation_ref=invocation_ref)
        if not found:
            response["diagnostics"].append(diagnostic("INVOCATION_RESERVATION_NOT_FOUND", "No matching invocation_ref exists in the existing UCAS job-record ledger; no scheduler query or resubmission was attempted."))
            return response, EXIT_UNKNOWN
        _, record = found
        supplied_key = request.get("idempotency_key")
        if supplied_key and supplied_key != record.get("idempotency_key"):
            raise RequestError("idempotency_key does not match the durable invocation reservation.")
        supplied_package = request.get("package", {})
        supplied_sha = request.get("package_sha256")
        if not supplied_sha and isinstance(supplied_package, dict):
            supplied_sha = supplied_package.get("sha256")
        if supplied_sha and supplied_sha != record.get("package_sha256"):
            raise RequestError("package_sha256 does not match the durable invocation reservation.")
        if record.get("job_id"):
            job_request = dict(request)
            job_request["job"] = {"job_id": str(record["job_id"])}
            return query_existing_job(job_request, reconciliation=True)
        state = record.get("state")
        if state == "PREPARED":
            response.update(response_for_record(request, record, "PREPARED"))
            response["diagnostics"].append(diagnostic("INVOCATION_PREPARED_NO_SUBMISSION", "The exact invocation is prepared but has no Slurm Job ID. Reconcile did not submit it.", "info"))
            return response, EXIT_OK
        if state not in {"SUBMITTING", "SUBMISSION_UNKNOWN"}:
            response["state"] = "BLOCKED"
            response["diagnostics"].append(diagnostic("INVOCATION_NOT_SUBMITTED", "The durable invocation is not in an uncertain submission state; reconcile will not submit or advance it."))
            return response, EXIT_BLOCKED
        job_name = record.get("remote", {}).get("job_name")
        if not isinstance(job_name, str):
            raise RequestError("The durable invocation record has no unique scheduler marker.")
        found_jobs, query_ok = find_scheduler_job(alias, job_name)
        if not query_ok:
            response["diagnostics"].append(diagnostic("SCHEDULER_RECONCILIATION_UNAVAILABLE", "UCAS could not complete the read-only exact-job-name lookup. No resubmission was attempted."))
            return response, EXIT_UNKNOWN
        if len(found_jobs) != 1:
            response["diagnostics"].append(diagnostic(
                "SUBMISSION_STILL_UNKNOWN",
                "The exact invocation marker did not resolve to exactly one Slurm Job ID. A zero or ambiguous match remains SUBMISSION_UNKNOWN; never resubmit this invocation.",
            ))
            response["diagnostics"].append(diagnostic("NO_RESUBMISSION_ATTEMPTED", "Reconcile is read-only and never issues sbatch.", "info"))
            return response, EXIT_UNKNOWN
        job_id = found_jobs[0]
        _, updated = ledger.update_invocation(root, invocation_ref, {
            "state": "SUBMITTED", "status": "SUBMITTED", "job_id": job_id,
            "slurm": {**record.get("slurm", {}), "state": "SUBMITTED"},
        })
        _, promoted = ledger.bind_invocation_job(root, invocation_ref, job_id)
        job_request = dict(request)
        job_request["job"] = {"job_id": job_id}
        return query_existing_job(job_request, reconciliation=True)
    except (RequestError, OSError, ValueError) as exc:
        response["state"] = "BLOCKED"
        response["diagnostics"].append(diagnostic("RECONCILIATION_BLOCKED", str(exc) if isinstance(exc, RequestError) else "The existing UCAS invocation ledger could not be read safely."))
        return response, EXIT_BLOCKED


def collect(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    created_paths: list[Path] = []
    try:
        root, alias, _ = local_connection_settings()
        audit = validate_preflight(request)
        _, record = find_prepared_record(root, request, audit)
        job_id = record.get("job_id")
        if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
            raise RequestError("collect requires the exact invocation to be bound to a known Slurm Job ID.")
        declared = record.get("selected_outputs")
        if not isinstance(declared, list) or not declared:
            raise RequestError("The existing job record contains no declared output allowlist.")
        if declared != audit["outputs"]:
            raise RequestError("The requested collect outputs do not exactly match the immutable prepared output allowlist.")
        job_request = dict(request)
        job_request["job"] = {"job_id": job_id}
        current, code = query_existing_job(job_request, reconciliation=False)
        if code != EXIT_OK or current.get("state") != "COMPLETED":
            response["state"] = current.get("state", "UNKNOWN")
            response["diagnostics"].append(diagnostic("COLLECTION_REQUIRES_COMPLETED_JOB", "Only a UCAS record with Slurm completion and the recorded application success marker may be collected."))
            return response, EXIT_BLOCKED
        remote_dir = record.get("remote", {}).get("directory")
        primary_path = record.get("primary_input", {}).get("path")
        if not isinstance(remote_dir, str) or not isinstance(primary_path, str):
            raise RequestError("The existing UCAS job record is missing its native remote/local directory binding.")
        verify_prepared_remote_workspace(alias, audit, record)
        destination_root = Path(primary_path).expanduser().resolve(strict=False).parent
        if not destination_root.is_dir():
            raise RequestError("The primary local input directory is unavailable; collect will not create a new directory.")
        for output in declared:
            relative = output["relative_path"].replace("%j", job_id)
            relative = safe_relative_path(relative, "selected output relative_path")
            remote_path = str(PurePosixPath(remote_dir) / relative)
            remote_sha, error = remote_file_digest(alias, remote_path)
            if error or not remote_sha or not SHA256_RE.fullmatch(remote_sha):
                raise RequestError("A declared UCAS output is missing or could not be hashed safely.")
            if output.get("sha256") and output["sha256"] != remote_sha:
                raise RequestError("A declared output SHA-256 does not match the remote bytes.")
            candidate = destination_root / PurePosixPath(relative).name
            if candidate.exists():
                if candidate.is_symlink() or not candidate.is_file():
                    raise RequestError("A local result destination exists but is not a regular file.")
                if sha256_file(candidate) != remote_sha:
                    candidate = destination_root / (candidate.stem + "." + job_id + candidate.suffix)
            if candidate.exists():
                if candidate.is_symlink() or not candidate.is_file() or sha256_file(candidate) != remote_sha:
                    raise RequestError("A collision-safe result filename already exists with different bytes; no overwrite was performed.")
            else:
                target = alias + ":" + shlex.quote(remote_path)
                copied = subprocess.run(
                    ["scp", "-q", "--", target, str(candidate)],
                    capture_output=True, text=True, timeout=180, check=False,
                )
                if copied.returncode != 0:
                    raise RequestError("An explicitly selected result file could not be retrieved.")
                created_paths.append(candidate)
                if sha256_file(candidate) != remote_sha:
                    candidate.unlink(missing_ok=True)
                    created_paths.remove(candidate)
                    raise RequestError("The downloaded result failed local SHA-256 verification.")
            response["outputs"].append({
                "artifact_ref": output["artifact_ref"], "role": output["role"],
                "format_id": output["format_id"], "sha256": remote_sha,
                "local_path": str(candidate.resolve()),
                "uri": candidate.resolve().as_uri(),
            })
        ledger = ledger_api()
        ledger.record_invocation_results(root, job_id, [item["local_path"] for item in response["outputs"]])
        response["state"] = "COMPLETED"
        response["package_sha256"] = audit["package_sha256"]
        response["backend_job_ref"] = {"kind": "ucas_slurm_job", "value": job_id}
        response["job_record_ref"] = "ucas-hpc-job-record:" + job_id
        response["diagnostics"].append(diagnostic("DECLARED_OUTPUTS_COLLECTED", "Only the immutable package's declared output files were retrieved and re-hashed locally.", "info"))
        return response, EXIT_OK
    except (RequestError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        for path in created_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        response["diagnostics"].append(diagnostic("COLLECTION_BLOCKED", str(exc) if isinstance(exc, RequestError) else "Selected output retrieval or integrity verification did not complete."))
        return response, EXIT_BLOCKED


def capabilities(_: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base({"operation": "capabilities"}, "READY")
    response["capabilities"] = {
        "capabilities": {"supported": True, "side_effects": "none"},
        "supported_operations": ["capabilities", "preflight", "validate_input", "prepare", "submit", "status", "reconcile", "collect"],
        "engine_names": ["cp2k", "orca", "lammps"],
        "lammps_package_capabilities": {
            "probe": "lmp_mpi -h Installed packages",
            "supported": ["MANYBODY", "REAXFF", "MOLECULE", "KSPACE", "EXTRA-PAIR", "ML-IAP"],
            "explicitly_unsupported": ["ML-MACE"],
            "unknown_packages": "fail_closed"
        },
        "preflight": {"supported": True, "side_effects": "local_read_only", "requires_backend_profile_id": True, "renders_backend_slurm_template": True},
        "validate_input": {"supported": True, "side_effects": "temporary_ucas_staging_then_cleanup", "scope": "cp2k_operations", "validates": ["CP2K --version", "executable path and SHA-256", "remote input SHA-256", "CP2K --check"], "never_submits": True},
        "prepare": {"supported": True, "side_effects": "remote_explicit_file_staging", "renders_slurm_script": True, "requires_resource_profile_id": True, "never_submits": True},
        "submit": {"supported": True, "side_effects": "one_slurm_submission", "requires_one_time_interactive_owner_credential": True, "authorization_binding": ["package_sha256", "calculation_operation"], "reserves_before_sbatch": True},
        "status": {"supported": True, "side_effects": "read_only_scheduler_query", "uses": "existing hpc_job_record.py ledger"},
        "reconcile": {"supported": True, "scope": "invocation_ref_or_known_job_id", "scheduler_lookup": "unique backend-generated job_name", "never_resubmits": True},
        "collect": {"supported": True, "side_effects": "explicit_selected_output_retrieval", "requires_completed_record": True, "returns": ["sha256", "local_path", "file_uri"]},
    }
    return response, EXIT_OK


def preflight(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    if request.get("_pipeline_contract") and not isinstance(request.get("package"), dict):
        try:
            root, _, _ = local_connection_settings()
            config = load_local_project_config(root)
            profiles = config.get("resource_profiles")
            template = Path(__file__).resolve().parent.parent / "templates" / "slurm" / "cp2k-2025.2-openmpi.slurm"
            if not isinstance(profiles, dict) or not profiles or not template.is_file():
                raise RequestError("Local UCAS resource profiles or the repository-owned CP2K template are unavailable.")
            response["state"] = "READY"
            response["diagnostics"].append(diagnostic(
                "UCAS_NATIVE_CALLABLE_READY",
                "The local UCAS callable CLI, resource profiles and repository-owned CP2K template are available. No remote command was run.",
                "info",
            ))
            return response, EXIT_OK
        except (RequestError, OSError) as exc:
            response["diagnostics"].append(diagnostic(
                "UCAS_LOCAL_CONFIGURATION_UNAVAILABLE",
                str(exc) if isinstance(exc, RequestError) else "The local UCAS configuration could not be read.",
            ))
            return response, EXIT_BLOCKED
    try:
        audit = validate_preflight(request)
    except RequestError as exc:
        response["diagnostics"].append(diagnostic("PREFLIGHT_VALIDATION_FAILED", str(exc)))
        return response, EXIT_BLOCKED
    except OSError:
        response["diagnostics"].append(diagnostic("PREFLIGHT_FILE_UNAVAILABLE", "A declared immutable input file could not be read; local paths are not returned."))
        return response, EXIT_BLOCKED
    response["state"] = "VALIDATED"
    response["package_sha256"] = audit["package_sha256"]
    response["input_digests"] = audit["input_digests"]
    response["script_sha256"] = audit["script_sha256"]
    response["resource_profile_id"] = audit["resource_profile_id"]
    response["files_verified"] = audit["files_verified"]
    response["diagnostics"].append(diagnostic(
        "UCAS_RESOURCE_PROFILE_AND_TEMPLATE_VALIDATED",
        "The backend resolved the named local UCAS resource profile, rendered its repository-owned Slurm template, and verified all explicitly declared immutable inputs. No SSH, SCP, or Slurm command was run.",
        "info",
    ))
    return response, EXIT_OK


def record_helper() -> Path:
    return Path(__file__).resolve().with_name("hpc_job_record.py")


def valid_runtime(_: dict[str, Any]) -> tuple[Path, str]:
    """Resolve the backend-local job-record root and SSH alias; ignore caller overrides."""
    root, alias, _ = local_connection_settings()
    return root, alias


def map_record_state(record: dict[str, Any]) -> str:
    status = str(record.get("status", "UNKNOWN")).upper()
    scheduler = str(record.get("slurm", {}).get("state", "UNKNOWN")).upper().split()[0].split("+")[0]
    application_ok = record.get("application", {}).get("normal_termination")
    if status == "PASS":
        return "COMPLETED"
    if status == "FAIL" or application_ok is False:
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
        # Do not echo helper output: it may contain machine-local paths or site details.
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
    if isinstance(job, dict) and job.get("job_id"):
        return query_existing_job(request, reconciliation=True)
    response = response_base(request, "SUBMISSION_UNKNOWN")
    invocation_ref = request.get("invocation_ref")
    if not isinstance(invocation_ref, str) or not invocation_ref.strip():
        response["diagnostics"].append(diagnostic("INVOCATION_REFERENCE_REQUIRED", "reconcile requires the exact invocation_ref or a known Slurm Job ID."))
        return response, EXIT_BLOCKED
    try:
        root, alias, _ = local_connection_settings()
        ledger = ledger_api()
        found = ledger.find_invocation(root, invocation_ref=invocation_ref)
        if not found:
            response["diagnostics"].append(diagnostic("INVOCATION_RESERVATION_NOT_FOUND", "No matching invocation_ref exists in the existing UCAS job-record ledger; no scheduler query or resubmission was attempted."))
            return response, EXIT_UNKNOWN
        _, record = found
        supplied_key = request.get("idempotency_key")
        if supplied_key and supplied_key != record.get("idempotency_key"):
            raise RequestError("idempotency_key does not match the durable invocation reservation.")
        supplied_package = request.get("package", {})
        supplied_sha = request.get("package_sha256")
        if not supplied_sha and isinstance(supplied_package, dict):
            supplied_sha = supplied_package.get("sha256")
        if supplied_sha and supplied_sha != record.get("package_sha256"):
            raise RequestError("package_sha256 does not match the durable invocation reservation.")
        if record.get("job_id"):
            job_request = dict(request)
            job_request["job"] = {"job_id": str(record["job_id"])}
            return query_existing_job(job_request, reconciliation=True)
        state = record.get("state")
        if state == "PREPARED":
            response.update(response_for_record(request, record, "PREPARED"))
            response["diagnostics"].append(diagnostic("INVOCATION_PREPARED_NO_SUBMISSION", "The exact invocation is prepared but has no Slurm Job ID. Reconcile did not submit it.", "info"))
            return response, EXIT_OK
        if state not in {"SUBMITTING", "SUBMISSION_UNKNOWN"}:
            response["state"] = "BLOCKED"
            response["diagnostics"].append(diagnostic("INVOCATION_NOT_SUBMITTED", "The durable invocation is not in an uncertain submission state; reconcile will not submit or advance it."))
            return response, EXIT_BLOCKED
        job_name = record.get("remote", {}).get("job_name")
        if not isinstance(job_name, str):
            raise RequestError("The durable invocation record has no unique scheduler marker.")
        found_jobs, query_ok = find_scheduler_job(alias, job_name)
        if not query_ok:
            response["diagnostics"].append(diagnostic("SCHEDULER_RECONCILIATION_UNAVAILABLE", "UCAS could not complete the read-only exact-job-name lookup. No resubmission was attempted."))
            return response, EXIT_UNKNOWN
        if len(found_jobs) != 1:
            response["diagnostics"].append(diagnostic(
                "SUBMISSION_STILL_UNKNOWN",
                "The exact invocation marker did not resolve to exactly one Slurm Job ID. A zero or ambiguous match remains SUBMISSION_UNKNOWN; never resubmit this invocation.",
            ))
            response["diagnostics"].append(diagnostic("NO_RESUBMISSION_ATTEMPTED", "Reconcile is read-only and never issues sbatch.", "info"))
            return response, EXIT_UNKNOWN
        job_id = found_jobs[0]
        ledger.update_invocation(root, invocation_ref, {
            "state": "SUBMITTED", "status": "SUBMITTED", "job_id": job_id,
            "slurm": {**record.get("slurm", {}), "state": "SUBMITTED"},
        })
        ledger.bind_invocation_job(root, invocation_ref, job_id)
        job_request = dict(request)
        job_request["job"] = {"job_id": job_id}
        return query_existing_job(job_request, reconciliation=True)
    except (RequestError, OSError, ValueError, RuntimeError) as exc:
        response["state"] = "BLOCKED"
        response["diagnostics"].append(diagnostic("RECONCILIATION_BLOCKED", str(exc) if isinstance(exc, RequestError) else "The existing UCAS invocation ledger could not be read safely."))
        return response, EXIT_BLOCKED


def blocked_operation(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    response = response_base(request, "BLOCKED")
    response["diagnostics"].append(diagnostic(
        "OPERATION_NOT_IMPLEMENTED",
        "The requested operation is not implemented by this UCAS callable-interface revision.",
    ))
    return response, EXIT_BLOCKED


def execute(request: dict[str, Any]) -> tuple[dict[str, Any], int]:
    # Preserve the contract identity across normalization. main() may pass an
    # already-normalized Pipeline request, while direct callers may pass the
    # original envelope; both forms must take the same engine-specific route.
    pipeline_contract = (
        request.get("contract_id") == "pipeline-hpc-call"
        or request.get("_pipeline_contract") is True
    )
    if request.get("contract_id") == "pipeline-hpc-call":
        request = normalize_pipeline_request(request)
    validate_request_envelope(request)
    operation = request["operation"]
    if operation == "capabilities":
        return capabilities(request)
    if operation == "preflight":
        if pipeline_contract and request.get("engine_name") in {"orca", "lammps"}:
            return pipeline_engine_preflight(request)
        return preflight(request)
    if operation == "validate_input":
        if request.get("_pipeline_contract") and request.get("engine_name") in {"orca", "lammps"}:
            return pipeline_engine_validate_input(request)
        return validate_input(request)
    if operation == "prepare":
        return prepare(request)
    if operation == "submit":
        return submit(request)
    if operation == "status":
        return query_existing_job(request, reconciliation=False)
    if operation == "reconcile":
        return reconcile(request)
    if operation == "collect":
        return collect(request)
    return blocked_operation(request)


def load_request(raw_path: str) -> dict[str, Any]:
    raw = sys.stdin.read() if raw_path == "-" else Path(raw_path).expanduser().read_text(encoding="utf-8")
    request = json.loads(raw)
    if not isinstance(request, dict):
        raise RequestError("The request root must be a JSON object.")
    return request


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", nargs="?", help="Optional operation supplied by the Pipeline argv contract")
    parser.add_argument("--request", required=True, help="UTF-8 JSON request file, or '-' to read stdin")
    parser.add_argument("--authorize", action="store_true",
                        help="issue a one-time owner credential after interactive confirmation; does not submit")
    args = parser.parse_args(argv)
    original_request: dict[str, Any] = {}
    pipeline_mode = False
    try:
        original_request = load_request(args.request)
        pipeline_mode = original_request.get("contract_id") == "pipeline-hpc-call"
        request = normalize_pipeline_request(original_request, args.operation) if pipeline_mode else original_request
        if args.operation and not pipeline_mode:
            if request.get("operation") and request["operation"] != args.operation:
                raise RequestError("The CLI operation argument does not match the operation in the request.")
            request["operation"] = args.operation
        response, code = issue_authorization(request) if args.authorize else execute(request)
        if pipeline_mode:
            response = pipeline_response(original_request, response)
    except (OSError, json.JSONDecodeError, RequestError, TypeError) as exc:
        if pipeline_mode:
            message = str(exc) if isinstance(exc, RequestError) else "The Pipeline request file could not be read."
            response = pipeline_error_response(original_request, message)
            code = EXIT_BLOCKED
        else:
            response = response_base({}, "BLOCKED")
            message = str(exc) if isinstance(exc, (json.JSONDecodeError, RequestError)) else "The request file could not be read."
            response["diagnostics"].append(diagnostic("INVALID_REQUEST", message))
            code = EXIT_INVALID_REQUEST
    except Exception as exc:
        if pipeline_mode:
            response = pipeline_error_response(original_request, "The UCAS callable operation failed closed: " + type(exc).__name__)
        else:
            response = response_base({}, "BLOCKED")
            response["diagnostics"].append(diagnostic("INTERNAL_INTERFACE_ERROR", type(exc).__name__))
        code = EXIT_UNKNOWN
    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
    if response.get("diagnostics"):
        first = response["diagnostics"][0]
        print(f"{first.get('code')}: {first.get('message')}", file=sys.stderr)
    return code



if __name__ == "__main__":
    raise SystemExit(main())

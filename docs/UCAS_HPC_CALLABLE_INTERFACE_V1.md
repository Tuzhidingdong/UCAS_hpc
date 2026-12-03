# UCAS HPC callable interface — contract 1.0

## Purpose and boundary

The CLI is the direct, machine-callable boundary for `hpc-remote-workflow`. Invoke it as a child process; do not route production HPC execution through OpenCode or another Agent runtime. UCAS remains authoritative for its SSH alias, storage layout, Slurm policy, job records, status and scientific completion checks.

The current implementation deliberately exposes only operations that can be backed by existing executable code. It does **not** claim that the full upload/submit/retrieval lifecycle is callable yet. Missing operations return typed `BLOCKED` responses; they never fall back to a second implementation.

## Invocation

From the repository root:

```powershell
python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\request.json
```

From an installed Skill copy, use the same relative path under the workspace. The process accepts UTF-8 JSON from `--request FILE`; `--request -` reads JSON from stdin. The caller should use an argument array (for example, Python `subprocess.run([sys.executable, cli_path, "--request", request_path], ...)`), never concatenate a shell command.

Exactly one JSON response object is written to stdout. Human-readable diagnostics are written to stderr. A valid response remains machine-readable when the operation is blocked.

## Operations and present support

| Operation | Support | Side effects | Behavior |
|---|---|---|---|
| `capabilities` | Yes | None | Reports the exact callable surface and blockers |
| `preflight` | Yes | Local read-only only | Verifies the supplied immutable package, hashes, resource-profile shape, and complete Slurm script; never contacts UCAS |
| `status` | Yes, for a known Slurm Job ID with an existing local job record | Read-only SSH/Slurm query through the existing helper | Calls `hpc_job_record.py sync` and `show`; does not create another ledger |
| `reconcile` | Limited | Read-only SSH/Slurm query through the existing helper | Works only when the caller already has the exact Job ID; without one it returns `SUBMISSION_UNKNOWN` and never submits |
| `prepare` | Not yet | None | `BLOCKED / REMOTE_STAGING_NOT_IMPLEMENTED` |
| `submit` | Not yet | None | `BLOCKED`; see the authorization/idempotency gate below |
| `collect` | Not yet | None | `BLOCKED / RESULT_COLLECTION_API_NOT_IMPLEMENTED` |

### Why submission is blocked

The existing Skill documents manual SCP staging, `sbatch`, and selective result retrieval, but the current executable helpers do not provide those as a callable lifecycle. More importantly:

1. The existing user authorization is instruction-level; there is no machine-verifiable authorization receipt bound to the exact package digest and operation.
2. `hpc_job_record.py` creates its record **after** `sbatch` returns a Job ID. It has no durable pre-submit reservation keyed by `invocation_ref`.
3. No executable operation maps an uncertain `invocation_ref` to a scheduler job after a lost `sbatch` response.
4. There is no reusable machine-callable SCP staging/result-collection helper.
5. The Skill has examples and Slurm templates, but no general machine-callable preparation contract covering all supported software/workload types.

A syntactically valid `authorization` object is checked for digest and operation binding, but that assertion alone is not accepted as proof of human authorization. Therefore **the CLI still blocks submission even when the field is present**. The minimum next implementation is a locally enforceable owner-approval handoff, a durable idempotency reservation in the existing UCAS job-record system, and read-only reconciliation by the exact invocation marker before any retry. Do not create a second job ledger. Until those pieces exist, there is no `sbatch` call in the CLI.

## Request envelope

All requests contain `contract_version: "1.0"`, `backend_id: "ucas_hpc"`, and an `operation`. Pipeline correlation fields are `invocation_ref` plus `pipeline.task_ref` and `pipeline.run_ref`.

`preflight` additionally requires:

- `calculation.operation`: UCAS calculation kind / operation label.
- `calculation.resource_profile`: a previously selected UCAS-approved profile with `partition`, `nodes`, `ntasks`, `cpus_per_task`, `memory`, and `walltime`. The currently documented partitions are `node`, `fat`, and `gpu`.
- `package.inputs`: an explicit, non-empty list of immutable file references. Every entry has `artifact_ref`, local-only `local_path`, and expected `sha256`.
- `package.script`: the complete supplied UCAS Slurm script, with `artifact_ref`, local-only `local_path`, and expected `sha256`.
- `package.selected_outputs`: an array of selected output names/references (may be empty).
- `package.sha256`: the canonical package digest defined below.

The `local_path` fields are used only on the local machine and are never echoed in the response. Directories are not accepted. Preflight checks resource-profile shape and verifies that the complete script's declared `#SBATCH` partition, nodes, tasks, CPUs-per-task, memory and walltime match the request. This is **not** a live account/ACL/capacity query; it does not approve a resource choice or connect to UCAS. The caller must supply a resource profile selected under the existing UCAS Skill rules.

`status` / `reconcile` require `job.job_id` and `runtime.project_root`; `runtime.connection_alias` defaults to `hpc` and is validated as a simple OpenSSH alias. These local settings are not echoed in responses.

A `submit` request must also supply an `authorization` object with `reference`, `decision: "APPROVED"`, `operation: "submit"`, and `package_sha256`. This is required request data, not a cryptographic authorization token. Current implementation checks binding but still returns `SAFE_SUBMISSION_NOT_IMPLEMENTED` and performs no remote action.

## Canonical package digest

The canonical digest is SHA-256 over UTF-8 JSON with sorted keys, separators `(',', ':')`, and `ensure_ascii=False`, for this manifest:

```python
manifest = {
    "calculation": request["calculation"],
    "inputs": sorted(
        [{"artifact_ref": x["artifact_ref"], "sha256": x["sha256"].lower()}
         for x in request["package"]["inputs"]],
        key=lambda x: (x["artifact_ref"], x["sha256"]),
    ),
    "script_sha256": request["package"]["script"]["sha256"].lower(),
    "selected_outputs": sorted(request["package"].get("selected_outputs", [])),
}
canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
package_sha256 = hashlib.sha256(canonical).hexdigest()
```

Machine-local file paths are excluded. Preflight hashes every listed file from disk and compares its digest with the declaration. The full `calculation` object, complete script digest, immutable artifact references/digests, and selected outputs are included.

## Response envelope

Every response contains `contract_version`, `backend_id`, `interface_version`, `workflow_revision`, `operation`, `state`, `backend_job_ref`, `job_record_ref`, `package_sha256`, `input_digests`, `outputs`, `diagnostics` and `observed_at_utc`, as applicable. Optional backend facts such as normalized Slurm state are nested under `slurm`. Responses never include local paths, SSH configuration, credentials, private keys, remote filesystem paths, or account details.

### Typed states

- `READY`: capabilities response emitted.
- `VALIDATED`: local input/script package and digest checks passed; **not staged** and **not submitted**.
- `SUBMITTED`, `PENDING`, `RUNNING`: known existing record and corresponding scheduler state.
- `AWAITING_VALIDATION`: Slurm is complete, but application-level normal termination is not confirmed in the existing record.
- `COMPLETED`: existing UCAS job record confirms Slurm `COMPLETED`, exit code `0:0`, and application-level success.
- `FAILED`: scheduler or recorded application result failed.
- `SUBMISSION_UNKNOWN`: the invocation reference cannot be resolved to a known job record. Never retry submission from this state.
- `BLOCKED`: unsupported operation, invalid package, missing capability, or safety gate.
- `UNKNOWN`: status could not be established from the existing record/scheduler query.

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | A structured response was produced for a supported operation (typed job state may still be `FAILED` or `UNKNOWN`) |
| `2` | Invalid JSON/request envelope or request schema |
| `4` | Safety/capability blocker; no prohibited side effect was attempted |
| `5` | Scheduler outcome or submission reconciliation remains unknown |

## Examples

Capabilities request:

```json
{"contract_version":"1.0","backend_id":"ucas_hpc","operation":"capabilities"}
```

Known-job status request:

```json
{
  "contract_version": "1.0",
  "backend_id": "ucas_hpc",
  "operation": "status",
  "job": {"job_id": "172047"},
  "runtime": {"project_root": "F:\\work\\project", "connection_alias": "hpc"}
}
```

Known-job reconciliation uses the same request with `operation` changed to `reconcile`. Invocation-only reconciliation returns `SUBMISSION_UNKNOWN`; it does not search by a guessed directory or resubmit.

## Native Windows acceptance

Run from a Windows PowerShell session with the repository or updated installed Skill available:

```powershell
python -m unittest discover -s .\tests\unit -v
python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\tests\fixtures\ucas-capabilities.request.json
```

For an installed Skill copy, use a sanitized temporary request file and point to its installed CLI path. Verify one JSON object on stdout, diagnostics only on stderr, paths with spaces/non-ASCII characters, and that preflight/submit (blocked)/invocation-only reconcile make no SSH/SCP/Slurm calls. `status` is the only present operation that contacts UCAS and should be exercised only for a known job when the owner explicitly authorizes the read-only check.

CI uses fake/local fixtures only. It must not contact UCAS, stage files, submit jobs, or run scientific calculations.

# UCAS HPC native callable interface — contract 1.0

## Ownership and invocation

The native child-process entry point is .agents/skills/hpc-remote-workflow/scripts/ucas_hpc_cli.py. UCAS owns its SSH alias, storage/workspace rules, module loading, Slurm resource profiles, Slurm template rendering, staging, submission, the job-record lifecycle, monitoring, recovery and selected result retrieval. Pipeline supplies immutable input references plus a backend-owned resource-profile identifier. Pipeline must not generate or send a Slurm script.

From a repository clone or installed workspace, invoke:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\request.json

A parent process must use an argv array and shell=False. Requests are UTF-8 JSON. Exactly one JSON response object is written to stdout; human diagnostics go to stderr. Local input paths and connection settings are not echoed in normal responses. Collected outputs intentionally include their owner-local path and file URI so Pipeline can hash and register the resulting local bytes.

## Supported operations

| Operation | Side effects | Contract behavior |
|---|---|---|
| capabilities | None | Advertises the exact callable operation set |
| preflight | Local read-only | Verifies package bytes and canonical digest, resolves the local UCAS resource-profile ID and renders/checks the repository Slurm template. No SSH, SCP or Slurm command |
| validate_input | Temporary explicit staging, CP2K checks, guarded cleanup | Captures CP2K --version and executable path/SHA-256, verifies staged file hashes and runs cp2k.psmp --check. Never calls sbatch |
| prepare | Explicit file staging into an owner-marked persistent workspace | Persists invocation/idempotency reservation in the existing job-record ledger before staging; stages only listed files and the UCAS-rendered script |
| submit | One Slurm submission | Requires a one-time interactive owner credential bound to exact package SHA-256 and calculation operation; consumes it and persists SUBMITTING before sbatch |
| status | Read-only scheduler query | Reuses hpc_job_record.py sync/show and its existing ledger |
| reconcile | Read-only scheduler query | Looks up the exact invocation_ref and unique UCAS-generated Slurm job name; never calls sbatch |
| collect | Explicit retrieval of listed result files | Requires application-complete job record, verifies remote/local SHA-256, returns local_path and file URI |

The currently callable production template is the repository-owned CP2K 2025.2/OpenMPI template. Other application/template combinations are not silently mapped to CP2K.

## Backend-owned resource profiles

Create a local hpc-project.json from templates/project-config/hpc-project.example.json. Keep that real local file private; do not commit it. The caller sends calculation.resource_profile as an identifier, not as a resource dictionary.

A UCAS-owned resource profile declares software, repository template, partition, nodes, ntasks, cpus_per_task, memory, walltime, and optional account, qos, gres and module. The backend resolves the connection alias, module, remote storage root and project directory from the local configuration. Request fields cannot override those settings. The project remote directory must remain inside the configured storage root.

The initial profile in the example is a template baseline only. Review task-specific resources and current account/partition availability before owner authorization. The profile does not constitute a live capacity or ACL check.

Slurm rendering replaces only known resource directives in cp2k-2025.2-openmpi.slurm. UCAS injects a unique job name and invocation marker. Module loading and the CP2K launch sequence remain in the backend template.

## Request envelope

Lifecycle requests use contract_version 1.0, backend_id ucas_hpc, operation, invocation_ref, idempotency_key, pipeline.task_ref/run_ref, calculation.operation, calculation.resource_profile, and package. The package contains:

- sha256: canonical immutable package digest;
- inputs: a non-empty list of explicit input Artifact descriptors;
- dependencies: optional additional explicit file descriptors;
- selected_outputs: a non-empty allowlist of output descriptors.

Each input/dependency descriptor has artifact_ref, local_path, sha256, relative_path, role and format_id. Exactly one input has role primary_input. local_path is read only on the caller machine and is not part of the package digest. Relative remote paths must be safe POSIX paths with no absolute path, traversal, control characters or option-like components. Symlinks, directories, wildcards and recursive transfer are rejected.

Each selected output descriptor has artifact_ref, relative_path, role and format_id, and may optionally include sha256. Exactly one output has role cp2k_output; it becomes the CP2K output filename. The collector can retrieve only this allowlist. Slurm output paths may use %j, which is expanded to the numeric Job ID during collection.

The canonical package digest is SHA-256 of UTF-8 JSON with sorted keys, compact separators and ensure_ascii=False:

    manifest = {
        "calculation_operation": calculation.operation,
        "resource_profile": calculation.resource_profile,
        "inputs": sorted portable input/dependency rows,
        "selected_outputs": sorted portable output descriptors,
    }

Each portable input/dependency row contains artifact_ref, lowercase sha256, relative_path, role and format_id. Each output descriptor contains artifact_ref, relative_path, role, format_id and optional sha256. Machine-local local_path values and private connection settings are excluded. preflight, prepare, submit and collect independently recompute the digest and hash every local input.

validate_input is a narrower CP2K-only operation and retains its dedicated input-manifest digest. It requires calculation.operation beginning with cp2k., one primary input, optional dependencies and a package.sha256. It does not require a resource profile or Slurm script.

## Native CP2K input validation

validate_input uses the locally configured SSH alias and CP2K module. It verifies the hashes of every explicit input/dependency, creates a unique mode-0700 temporary workspace with an ownership marker, stages only those files, verifies remote hashes, captures CP2K --version and the resolved cp2k.psmp path/SHA-256, then runs cp2k.psmp --check on the primary input. It never creates a job record or calls Slurm.

Cleanup removes only a workspace with the matching random owner marker. A timeout, transfer failure, evidence gap, hash mismatch, failed --check or unconfirmed cleanup returns BLOCKED. A successful response has state VALIDATED and a validation object containing version evidence, executable path/SHA-256, check status/output, staged file count and temporary_workspace_cleaned=true.

## One-time owner authorization

A JSON APPROVED flag is not a credential. Submission is allowed only with a one-time credential issued after interactive owner presence:

1. Prepare the exact immutable package.
2. Save a submit request using the same invocation_ref, idempotency_key, package digest and calculation operation, with operation set to submit.
3. Run the local interactive authorization action:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\submit.request.json --authorize

4. Review the exact package digest and calculation operation displayed by the CLI, then type the full approval phrase shown on stderr.
5. The CLI returns an opaque credential once. The caller includes authorization.authorization_ref, authorization.credential, authorization.package_sha256 and authorization.calculation_operation in the submit request.

The ten-minute credential is bound to the exact prepared reservation. The existing job record stores only the credential SHA-256, binding, expiry and consumed timestamp, not the clear credential. Missing, expired, consumed or mismatched credentials are rejected before sbatch. The credential must remain local and private. This is an interactive local owner-presence gate, not a portable cryptographic signature.

## Idempotency, submission and recovery

The reservation is stored in the existing .agents/skills/hpc-remote-workflow/.hpc/job-records directory using the existing hpc_job_record.py schema/helper. There is no second job ledger. The reservation binds invocation_ref, idempotency_key, package_sha256, calculation_operation, profile, inputs, owner marker and unique backend-generated job name.

Before sbatch, submit obtains the single-writer ledger lock and atomically claims PREPARED to SUBMITTING while consuming authorization. Only then is sbatch --parsable called. A confirmed Job ID promotes the same record into its existing numeric Job-ID record path.

A disconnected SSH process, timeout or ambiguous sbatch receipt persists SUBMISSION_UNKNOWN. Do not submit again. Reconcile with the exact invocation_ref (and idempotency_key when available). UCAS queries squeue and sacct for the exact unique backend-generated job name. Exactly one numeric Job ID is bound to the existing record. Zero or multiple matches stay SUBMISSION_UNKNOWN. Reconcile never issues sbatch.

A confirmed non-zero sbatch exit is recorded as rejected/failed; the same invocation is not automatically retried. Correct the issue and start a new invocation only after review.

## Result collection

collect requires the exact invocation reservation, a bound Job ID, and the existing record to report scheduler completion, exit code zero and application-level success. It retrieves only the selected_outputs stored in the immutable package. Every remote target is checked as a regular non-symlink file and hashed before transfer. Files are SCPed individually into the primary input's parent directory, hashed again locally and registered through hpc_job_record.py.

Identical local files are reused. A differing basename receives a Job-ID suffix. A second differing collision is blocked; nothing is overwritten. Each collected output returns artifact_ref, role, format_id, sha256, local_path and file:// URI. Large trajectories or undeclared outputs are never downloaded implicitly.

## Typed states and exit codes

States include READY, VALIDATED, PREPARED, SUBMITTED, PENDING, RUNNING, AWAITING_VALIDATION, COMPLETED, FAILED, SUBMISSION_UNKNOWN, BLOCKED and UNKNOWN.

- VALIDATED means local package/profile/template checks passed, or validate_input completed CP2K --check. It does not mean submitted.
- PREPARED means only declared inputs and the backend-rendered script are staged and the durable reservation exists.
- SUBMISSION_UNKNOWN means sbatch may have reached Slurm. Reconcile; never retry.
- COMPLETED means the existing UCAS record confirms Slurm completion, exit code zero and application success.
- BLOCKED means a schema, capability, validation, authorization or safety gate failed.

| Exit code | Meaning |
|---:|---|
| 0 | Structured response produced for a supported operation; inspect typed state |
| 2 | Invalid JSON or request envelope |
| 4 | Validation, capability, authorization or lifecycle gate blocked |
| 5 | Submission or reconciliation remains unknown |

## Native Windows acceptance

From a PowerShell clone of this branch:

    python -m py_compile .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py
    python -m unittest discover -s .\tests\unit -v
    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\tests\fixtures\ucas-capabilities.request.json

Copy the example profile to local hpc-project.json and review its paths and resource profile before preflight/prepare. Use synthetic local fixture files for offline preflight. Tests mock every SSH/SCP/Slurm transport. CI must never contact UCAS, transfer files, submit jobs or run a scientific calculation. Native live acceptance requires the owner's configured SSH alias and an explicit owner-directed action; the interactive authorization remains a separate human step.

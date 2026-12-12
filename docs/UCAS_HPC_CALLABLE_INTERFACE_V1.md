# UCAS HPC native callable interface — contract 1.0

## Ownership boundary

The executable boundary is .agents/skills/hpc-remote-workflow/scripts/ucas_hpc_cli.py. UCAS owns its connection alias, local project configuration, module loading, approved resource profiles, Slurm template rendering, staging, scheduler commands, job records, reconciliation and output collection. Pipeline supplies immutable package descriptors, an operation, stable invocation/idempotency identity and a UCAS resource-profile identifier. Pipeline never creates or sends Slurm scripts and never invokes SSH, SCP or Slurm itself.

The CLI supports two process envelopes:

1. UCAS v1 request: contract_version "1.0", backend_id "ucas_hpc", and UCAS-native request fields.
2. Pipeline shared process envelope: contract_id "pipeline-hpc-call", contract_version "1.0.0", backend_id "ucas", plus Pipeline-owned invocation/package fields. The CLI translates this envelope into the same internal UCAS lifecycle and wraps its response into Pipeline's 1.0.0 response format.

Both execute in the same installed CLI; there is no second HPC implementation.

## Process invocation

UCAS-native callers use:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\request.json

Pipeline's generic pipeline_hpc_callable_v1 process protocol appends the operation before the request argument:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py prepare --request .\request.json

A parent process must provide an argv array and shell=False. Requests are UTF-8 JSON files. Exactly one JSON object goes to stdout; human diagnostics go to stderr. Request files and credentials must remain in the same user's private local workspace and be deleted by the caller after invocation. Local input paths and connection settings are never echoed in standard lifecycle responses. collect intentionally returns output local_path and file:// URI to the same-workstation caller.

The optional --authorize flag issues a one-time owner credential from an interactive terminal. It is separate from submission and does not run sbatch.

## Supported capabilities

| Operation | Effects | Behavior |
|---|---|---|
| capabilities | None | Reports supported operations and exact interface version |
| preflight | Local read-only | Re-hashes explicit inputs, resolves the named local resource profile, renders and syntax-checks the UCAS Slurm template; no SSH/SCP/Slurm |
| validate_input | Temporary explicit staging, CP2K validation, guarded cleanup | Runs CP2K --version, captures executable path/SHA-256, verifies remote input hashes, runs cp2k.psmp --check; never calls sbatch and creates no job record |
| prepare | Explicit input/script staging | Reserves invocation in the existing job-record ledger before staging only declared files plus the backend-rendered Slurm script |
| submit | One scheduler submission | Requires a one-time interactive owner credential bound to exact package digest and calculation operation; atomically consumes it and records SUBMITTING before sbatch |
| status | Read-only scheduler query | Uses existing hpc_job_record.py sync/show and its existing ledger |
| reconcile | Read-only exact scheduler lookup | Resolves exact invocation_ref using its unique backend-generated Slurm job name; never resubmits |
| collect | Explicit selected-output SCP only | Requires scheduler and application success, re-hashes remote/local bytes and returns local paths and file URIs |

The current renderer supports the UCAS-owned cp2k-2025.2-openmpi.slurm template and the cp2k/2025.2-openmpi module. Other applications/templates are blocked rather than silently run under CP2K.

## UCAS-local resource profile

Create a private local hpc-project.json from templates/project-config/hpc-project.example.json. Keep the real local configuration out of Git. The backend resolves the connection alias, project workspace, remote project directory, module and resource profile from that file. Request fields cannot override private backend settings.

Pipeline sends package.resource_profile as a profile identifier string. The UCAS adapter maps that identifier to the local resource_profiles dictionary. Each profile defines software, template, module, partition, nodes, ntasks, cpus_per_task, memory, walltime, and optional account, qos, gres, plus an output_files map. The output map resolves Pipeline output roles (for example cp2k_output or slurm_stdout) to relative filenames and format IDs owned by UCAS. Exactly one cp2k_output descriptor is required for the current template.

The example profile is an illustrative baseline, not a live capacity/ACL check or production recommendation. Review resource sizing and current partition/account availability before owner authorization. The project remote directory must be absolute and remain inside storage.remote_project_root.

Slurm rendering changes only known #SBATCH resource directives in the repository template. UCAS generates the job name and unique invocation marker, adds the marker to the Slurm comment, and leaves module loading and CP2K launch command backend-owned.

## UCAS-native request

All UCAS-native requests include contract_version "1.0", backend_id "ucas_hpc" and operation.

For preflight, prepare, submit and collect, the request includes invocation_ref, idempotency_key, pipeline.task_ref/run_ref, calculation.operation, calculation.resource_profile, package.sha256, package.inputs, optional package.dependencies and package.selected_outputs.

Each input/dependency entry has artifact_ref, local-only local_path, expected sha256, safe relative POSIX relative_path, role and format_id. Exactly one input has role primary_input. Directories, symlinks, recursive directories, wildcards, traversal, absolute remote paths, control characters and option-like path components are rejected.

Each selected output descriptor has artifact_ref, relative_path, role and format_id, and may include a declared sha256. The descriptor list is the collection allowlist. Exactly one descriptor must use role cp2k_output; that relative path becomes the CP2K output filename. A filename containing %j is expanded to the exact numeric Slurm Job ID during collection. Additional roles must be mapped by the selected UCAS resource profile's output_files map.

The UCAS-native package digest is SHA-256 over canonical UTF-8 JSON (sort_keys true, separators comma/colon, ensure_ascii false) for this manifest:

    {
      "calculation_operation": calculation.operation,
      "resource_profile": calculation.resource_profile,
      "inputs": sorted portable input/dependency rows by artifact_ref and relative_path,
      "selected_outputs": sorted output descriptors by artifact_ref and relative_path
    }

Each portable input/dependency row contains artifact_ref, lowercase sha256, relative_path, role and format_id. Each output descriptor contains artifact_ref, relative_path, role, format_id and optional sha256. Machine-local local_path values and private connection settings are excluded. preflight, prepare, submit and collect recompute the digest and hash every local input.

validate_input is a narrower CP2K-only operation: calculation.operation begins with cp2k., package supplies one primary input and any explicit dependencies, and the digest covers the CP2K calculation plus portable file descriptors and selected output strings. It does not require a Slurm script or resource profile in UCAS-native mode.

## Pipeline pipeline_hpc_callable_v1 request

Pipeline's generic shared process envelope is accepted in the CLI operation form:

    python ucas_hpc_cli.py prepare --request private-request.json

The request contains contract_id "pipeline-hpc-call", contract_version "1.0.0", backend_id "ucas", operation, invocation_id, idempotency_key, pipeline_reference, package and optional authorization/prepared/job references. The package carries package_id, calculation_operation, resource_profile, requested_outputs (output role names), inputs and dependencies. Input descriptors include artifact_id, sha256, format_id, role, local_path and optional name. Dependencies include reference, sha256, format_id, role, local_path and optional name.

Pipeline package_sha256 is recomputed using Pipeline's package_identity manifest: calculation_operation, resource_profile, sorted requested_outputs, input (artifact_id, sha256, format_id, role) rows, and dependency (reference, sha256, format_id, role, name) rows. Local paths are excluded. The bridge re-hashes every local file and translates it to the UCAS-native manifest. Each requested output role is resolved only through the backend-owned resource_profiles[resource_profile].output_files map; Pipeline never sends an output path or Slurm script.

validate_input accepts the Pipeline package form produced by BackendCallableHpcAdapter. Its calculation_operation is cp2k.validate_input and its profile ID remains part of Pipeline package identity; UCAS still creates a disposable workspace without a job record.

The generic pipeline_hpc_callable_v1 protocol uses the shared contract_id/contract_version envelope. Do not confuse it with Pipeline's older ucas_hpc_cli_v1 translator: that consumer-side translator currently limits calls to capabilities, known-job status and reconcile before the request reaches UCAS. A Pipeline runtime profile that needs the complete lifecycle must select protocol pipeline_hpc_callable_v1 and an argv array pointing to this CLI. This backend PR does not alter the separate Pipeline repository's protocol selector.

## Pipeline response mapping

The UCAS bridge returns Pipeline's shared response identity: contract_id "pipeline-hpc-call", contract_version "1.0.0", backend_id "ucas", same operation and invocation_id, typed state, backend_interface_version, backend_workflow_revision, package_sha256, diagnostics and outputs. PREPARED includes an opaque prepared_reference. A known job includes job_reference with opaque_id set to the numeric Slurm Job ID. Collected outputs contain artifact_id, role, format_id, SHA-256, local_path and file URI. Scheduler and application state evidence are mapped separately.

Pipeline must independently re-hash a collected local file before Artifact registration and continue its own application/CST validation. A backend COMPLETED response is not a substitute for downstream Artifact integrity checks.

## CP2K validate_input evidence

validate_input uses the UCAS-local connection alias and preferred CP2K module. It verifies every explicit input/dependency SHA-256, creates a unique mode-0700 temporary directory with a random owner token, stages only listed files, hashes every staged file remotely, captures cp2k.psmp --version, resolves executable path and SHA-256, then runs cp2k.psmp --check on the primary input. It never calls sbatch, squeue or sacct; it creates no job record.

Cleanup removes only the random marker-owned workspace. A timeout, transfer failure, missing evidence, digest mismatch, failed --check or unconfirmed cleanup returns BLOCKED. Success returns VALIDATED and validation evidence: CP2K version/evidence, executable path/SHA-256, check status/output, staged file count and temporary_workspace_cleaned=true.

## One-time owner authorization

A caller-supplied APPROVED boolean, free-form string or JSON assertion is not an owner credential. This backend's submit gate uses an interactive local owner-presence handoff:

1. Successfully prepare the exact invocation and package.
2. Save a submit request retaining the same invocation_ref, idempotency_key, package SHA-256 and calculation operation.
3. Run the CLI in an interactive owner terminal:

       python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\submit.request.json --authorize

4. Review the exact package digest and operation printed by the CLI and type the exact approval phrase.
5. The CLI returns an opaque one-time authorization.credential, authorization_ref, exact package_sha256 and exact calculation_operation. Pass this object only to the matching submit.

The credential expires after ten minutes, is single-use, and is stored in the existing job record only as a SHA-256 digest plus binding, expiry and consumption timestamp. It must never be committed or placed in a shared log. This is an interactive local owner-presence gate, not a portable digital signature. Missing, expired, consumed or mismatched credentials fail closed before sbatch.

## Existing ledger, idempotency and recovery

The reservation resides inside the existing .agents/skills/hpc-remote-workflow/.hpc/job-records directory and uses the existing hpc_job_record.py schema/helper. No second ledger is created. A reservation binds invocation_ref, idempotency_key, package_sha256, calculation_operation, profile, declared inputs, generated script digest, remote workspace owner token and unique backend-generated job name.

Before sbatch, submit obtains the single-writer ledger lock and atomically transitions PREPARED to SUBMITTING while consuming authorization. Only after that durable state is saved does UCAS invoke sbatch --parsable. A confirmed Job ID promotes the same record to its existing numeric Job-ID record filename.

A lost SSH response, timeout, malformed receipt or unparseable Job ID becomes SUBMISSION_UNKNOWN. Do not call submit again for that invocation. reconcile reads the existing reservation and asks squeue/sacct for its exact unique job name. Exactly one numeric Job ID is bound to the same record. Zero or ambiguous matches remain SUBMISSION_UNKNOWN. Reconciliation never calls sbatch.

A confirmed non-zero sbatch exit is recorded as rejected/failed; no automatic retry is offered. Correct the issue and create a new invocation only after owner review.

Before submit or collect, UCAS re-checks the ownership marker and SHA-256 of every staged input plus the rendered Slurm script. A changed or missing staged file blocks the operation.

## Selective result collection

collect requires a known Job ID and the existing UCAS record to report scheduler completion, exit code zero and application-level normal termination. It retrieves only selected_outputs persisted in the immutable invocation record. Each remote target must be a regular non-symlink file; UCAS hashes it before transfer, SCPs that one file, then verifies the local SHA-256.

Results are placed beside the primary input. Existing identical bytes are reused; if a basename exists with different bytes a Job-ID suffix is used; an additional conflicting suffix is blocked. The same helper registers each result in the existing job record. Every result returns artifact_ref/artifact_id, role, format_id, exact sha256, resolved local_path and file:// URI. No trajectory, directory or undeclared output is collected implicitly.

## States and exit codes

States include READY, VALIDATED, PREPARED, SUBMITTED, PENDING, RUNNING, AWAITING_VALIDATION, COMPLETED, FAILED, SUBMISSION_UNKNOWN, BLOCKED and UNKNOWN.

- VALIDATED: local package/profile/template checks passed, or CP2K --check passed; not a submission.
- PREPARED: only declared inputs and the backend-generated Slurm script are staged; durable invocation reservation exists.
- SUBMISSION_UNKNOWN: Slurm may have accepted the job; reconcile the same invocation and never resubmit.
- COMPLETED: existing record confirms Slurm completion, zero exit and application-level success.
- BLOCKED: schema, integrity, capability, authorization or lifecycle gate failed.

| Exit code | Meaning |
|---:|---|
| 0 | A structured response was emitted for a supported operation; inspect its typed state |
| 2 | Invalid JSON or request envelope |
| 4 | Validation, authorization, capability or lifecycle gate blocked |
| 5 | Submission or reconciliation remains unknown |

## Windows offline acceptance

From a PowerShell clone of this branch:

    python -m py_compile .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py
    python -m unittest discover -s .\tests\unit -v
    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\tests\fixtures\ucas-capabilities.request.json

Copy the example profile to local hpc-project.json and review paths, resources and requested output-role mappings before preflight/prepare. For a Pipeline integration smoke call use the generic argv form <cli> capabilities --request <private-json>. Tests use synthetic local files and mock every SSH/SCP/Slurm boundary. CI must never contact UCAS, stage files, submit a job or run a scientific calculation. Live Windows acceptance is separate and requires the owner's configured alias plus explicit owner direction.


## Multi-engine input validation

The shared Pipeline envelope carries root-level `engine_name` (`cp2k`, `orca`, or `lammps`) and the immutable package's `calculation_operation`; missing, unknown, or inconsistent engine identities fail before transport. CP2K retains the existing `cp2k.psmp --check` path. ORCA validates deck geometry/dependencies and probes its configured module, executable identity, and OpenMPI. LAMMPS validation is tied to `lammps/22Jul2025` and `lmp_mpi`: the backend probes `lmp_mpi -h`, parses Installed packages, infers requirements from the immutable deck, and accepts a requirement only when it is both probed and on the explicit allowlist `MANYBODY`, `REAXFF`, `MOLECULE`, `KSPACE`, `EXTRA-PAIR`, `ML-IAP`. `ML-MACE` and any package outside the allowlist or missing from the probe are rejected. Missing/empty package-probe evidence is a hard failure. Validation uses a disposable `run 0` deck; the source input is unchanged and no job is submitted.

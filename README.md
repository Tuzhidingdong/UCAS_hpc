# UCAS HPC Remote Workflow

A project-local Agent Skill for using the UCAS HPC cluster from a Windows workstation while keeping modeling, scripting, visualization, and post-processing in the local workspace.

The remote cluster is a **compute execution target**, not a remote desktop or mounted drive.

## Repository layout

```text
UCAS_hpc/
├── .agents/
│   └── skills/
│       └── hpc-remote-workflow/
│           ├── SKILL.md
│           ├── references/
│           │   ├── software-catalog.md
│           │   ├── slurm-and-storage.md
│           │   └── advanced-operations.md
│           ├── tests/software-smoke/   # bundled by install.ps1
│           ├── scripts/
│           │   ├── hpc_job_record.py
│           │   ├── hpc_resource_advisor.py
│           │   ├── hpc_job_diagnose.sh
│           │   ├── hpc_gpu_build_probe.sh
│           │   └── normalize_slurm.ps1
│           └── templates/
├── scripts/
│   └── software_module_inventory.sh  # read-only module/executable inventory
├── tests/
│   ├── software-smoke/                # source suite; copied into installed Skill
│   ├── validation/                    # dated application validation reports
│   ├── unit/                          # local helper tests; no HPC job needed
│   └── smoke/
│       ├── README.md
│       ├── hello-world.slurm
│       └── payload.txt
├── .gitattributes
├── install.ps1
└── README.md
```

## Install into a local project

In Windows PowerShell:

```powershell
git clone https://github.com/Tuzhidingdong/UCAS_hpc.git
cd UCAS_hpc
.\\install.ps1 -WorkspacePath "F:\\path\\to\\your\\local-project"
```

The installer copies the Skill into:

```text
<workspace>/.agents/skills/hpc-remote-workflow/
```

To update an existing installation after pulling new repository changes:

```powershell
git pull origin main
.\\install.ps1 -WorkspacePath "F:\\path\\to\\your\\local-project" -Force
```

If PowerShell blocks local script execution, the temporary process-only workaround is:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
```

The installer copies the Skill, the software smoke-test inputs, and the read-only module inventory helper. It does not modify SSH configuration, contact the HPC, upload data, install software, or submit jobs.

## Connection

The workstation should have an OpenSSH config alias named `hpc` that reaches the login node through the `master` jump host. This alias has been validated by the project owner.

Never put a private key, password, token, or other credential in this repository.

## End-to-end smoke test

Follow [tests/smoke/README.md](tests/smoke/README.md). The test transfers two tiny files, checks their SHA-256 digests, submits a one-CPU/five-second Slurm job, verifies the Job ID and accounting state, inspects the log, and retrieves the small scheduler log. It does not run CP2K or touch existing calculation data. The remote test directory is retained for inspection; no automatic cleanup is performed.

The repository includes `.gitattributes` rules that force LF checkout for Linux shell and Slurm scripts. For scripts created or edited elsewhere on Windows, make a staging copy and use:

```powershell
.\\.agents\\skills\\hpc-remote-workflow\\scripts\\normalize_slurm.ps1 -Path ".\\.hpc-staging\\job.slurm"
```

This helper writes UTF-8 without BOM and LF-only line endings. Recalculate SHA-256 after normalization.

## Result retrieval destination

By default, selected result files are downloaded directly into the directory containing the primary local application input. No separate local results/output/download directory is created. Existing files are never overwritten silently: identical files are skipped by hash; differing files receive a Job-ID suffix in the same input directory. See the result-retrieval policy in the Skill.

## Batch scientific-software smoke suite

The official-example-based batch validation pack is in [tests/software-smoke/README.md](tests/software-smoke/README.md). The 2026-11-10 batch run passed seven applications: CP2K, LAMMPS, ORCA, GROMACS, R, Gaussian 16, and Quantum ESPRESSO. AMBER, NAMD, VASP, and WRF were correctly classified as BLOCKED because they require project input files or authorization. See the [full validation report](tests/validation/2026-11-10-software-smoke-suite.md) and [machine-readable manifest](tests/software-smoke/manifest.tsv).

The Skill now includes a local job ledger, SSH-based read-only Slurm record synchronization, evidence-based resource advice from matching production runs, bounded failure triage, and an optional staged L20 build/device probe. Local helper unit tests are in `tests/unit/`. The suite is not a performance benchmark; small smoke-test resource values are never used as production resource recommendations.

## Current scope

- Read-only remote discovery and status checks.
- Local job history with input/script SHA-256 and scheduler/application state.
- Read-only SSH synchronization of Slurm allocation and step-level metrics.
- Resource advice grounded only in matching successful production jobs.
- Bounded failure diagnostics and optional L20 capability probing.
- Explicit local-to-remote project mapping.
- Selective file transfer with SHA-256 verification.
- Slurm script preparation, submission, monitoring, and accounting.
- Bounded log inspection and selective result retrieval.
- Reuse of administrator-provided software modules, with user-managed installations as a fallback.

The CP2K 2025.2/OpenMPI 5.0.8/PLUMED 2.9.3 environment passed module and executable identity checks. The basic transfer/Slurm smoke test passed with Job ID `172042`. A short 3-step H2O-64 CP2K MD application smoke test then passed with Job ID `172047`; see [the validation record](tests/validation/2026-11-10-cp2k-h2o64.md). This is an application-level startup and short-run validation, not evidence of long-time MD stability or production performance.

## Safety defaults

- Never run substantial calculations on the login node.
- Never download an entire trajectory or calculation directory by default.
- Never delete or overwrite remote data without explicit authorization.
- Never cancel jobs without explicit authorization.
- Never infer GPU support from the presence of a GPU partition. Verify the exact application build and runtime separately.
- Do not treat cluster-wide free storage as the user's personal quota.


## Direct callable interface (contract v1.0)

The installed hpc-remote-workflow Skill exposes a native JSON CLI. UCAS owns connection, module, resource profile, script rendering, staging, scheduler and result collection. Pipeline sends immutable file references plus a resource-profile identifier; it does not send Slurm scripts.

UCAS-native invocation:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py --request .\request.json

Pipeline generic process invocation:

    python .\.agents\skills\hpc-remote-workflow\scripts\ucas_hpc_cli.py prepare --request .\private-request.json

Supported operations are capabilities, preflight, validate_input, prepare, submit, status, reconcile and collect. validate_input captures CP2K --version, executable path/SHA-256 and --check evidence in a temporary marked workspace, then removes it. prepare stages only declared inputs and the UCAS-rendered template. submit requires a one-time interactive owner credential and persists the invocation reservation in the existing .hpc/job-records ledger before sbatch. A lost submit response becomes SUBMISSION_UNKNOWN; reconcile uses the exact invocation marker and never resubmits. collect returns only declared outputs with hashes and local file URIs.

For Pipeline, configure the generic pipeline_hpc_callable_v1 protocol and an argv array pointing to this CLI. Pipeline's older specialized ucas_hpc_cli_v1 consumer adapter still limits calls to capabilities/status/reconcile; use the generic process protocol until that consumer-side hard gate is revised. Keep the real hpc-project.json and authorization credential private.

See docs/UCAS_HPC_CALLABLE_INTERFACE_V1.md and the request/response schemas for exact digests, output-role mappings, owner authorization and Windows acceptance commands.


### ORCA and LAMMPS validation

The callable interface adds ORCA and LAMMPS engine-specific preflight and validation without replacing existing CP2K validation or the UCAS job lifecycle. LAMMPS capabilities are probed from `lmp_mpi -h`; only the detected subset of `MANYBODY`, `REAXFF`, `MOLECULE`, `KSPACE`, `EXTRA-PAIR`, and `ML-IAP` is accepted. `ML-MACE`, unknown packages and unprobed packages fail closed.

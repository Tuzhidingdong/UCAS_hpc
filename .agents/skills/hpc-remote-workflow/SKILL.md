---
name: hpc-remote-workflow
description: Operate the UCAS HPC cluster from a local Windows Antigravity workspace using SSH, SCP, Slurm, bounded log inspection, and selective result retrieval. Use when the user asks to upload inputs, submit or monitor HPC jobs, inspect remote logs, check software environments, or retrieve selected outputs.
---

# UCAS HPC Remote Workflow

## Mission and operating model

Keep the authoritative project workspace on the local Windows machine. Use the UCAS HPC only as a remote compute environment.

- Local: modeling, input preparation, Python scripts, visualization, data analysis, and manuscript work.
- Remote: software execution, Slurm scheduling, calculation data, checkpoints, and large trajectories.
- Transport: SSH for commands and status; SCP for explicitly selected files. Use rsync only after confirming it is installed on both endpoints.
- Do not mount GPFS as a Windows drive and do not move the development workspace to the login node.

Read the relevant reference before acting:
- Cluster identity, SSH alias, accounts, partitions: [ucas-hpc-profile.md](references/ucas-hpc-profile.md)
- Software modules and build facts: [software-catalog.md](references/software-catalog.md)
- Storage and scheduler rules: [slurm-and-storage.md](references/slurm-and-storage.md)

## Verified connection

The local OpenSSH alias is `hpc`. Keep the login hostname, port, username, jump-host alias, and private key only in the workstation's local SSH configuration. Never read, copy, print, upload, or commit private key material.

Before a remote operation, use a small read-only check when the connection state is uncertain:

```powershell
ssh hpc "hostname; whoami; pwd"
```

Confirm the expected login identity from the workstation's private SSH configuration. A password prompt or authentication failure is a connection problem; do not repeatedly retry passwords or alter server authentication settings.


## Machine-callable interface

The native child-process entry point is scripts/ucas_hpc_cli.py; its contract is ../../../docs/UCAS_HPC_CALLABLE_INTERFACE_V1.md. The installer copies the CLI, hpc_job_record.py, repository Slurm template and contract schemas into the installed Skill. Parent processes must use argv arrays and shell=False; do not route through OpenCode or another Agent runtime.

The CLI accepts both the UCAS-native v1 request and Pipeline's shared pipeline-hpc-call/1.0.0 envelope. For Pipeline's generic process protocol, invoke ucas_hpc_cli.py <operation> --request <private-json-file> and configure protocol pipeline_hpc_callable_v1 in local-only runtime configuration. Pipeline's specialized ucas_hpc_cli_v1 adapter currently blocks prepare/validate_input/submit/collect before calling UCAS; do not select that legacy adapter for a full lifecycle until its operation gate is updated.

- Pipeline sends immutable input/dependency descriptors, calculation_operation, resource_profile ID and requested output roles. It never sends Slurm directives, a script, SSH alias or remote paths.
- preflight resolves local hpc-project.json and renders the repository-owned CP2K Slurm template without remote side effects.
- CP2K validate_input stages only explicitly named inputs into a unique owner-marked temporary workspace, verifies remote hashes, captures version/executable SHA-256, runs cp2k.psmp --check and cleans only its own workspace. ORCA validates .inp geometry/dependencies and OpenMPI runtime. LAMMPS verifies in.lammps, structure.data and potential sidecar hashes, probes lmp_mpi -h for Installed packages, then runs only a disposable run 0 deck.
- prepare stages only declared files plus the backend-rendered Slurm script and persists invocation/idempotency reservation in the existing .hpc/job-records ledger.
- submit requires a one-time owner credential. Issue it separately in an interactive terminal using ucas_hpc_cli.py --request submit-request.json --authorize; inspect the exact package digest and calculation operation, then type the phrase shown. The credential expires after ten minutes, is accepted once and is stored only as a SHA-256 digest in the local job record. A JSON APPROVED flag is not sufficient.
- A disconnected/ambiguous submit response becomes SUBMISSION_UNKNOWN. Reconcile the same invocation_ref against the unique backend-generated Slurm job name. Never resubmit the uncertain invocation.
- collect retrieves only selected output roles declared by the immutable package and mapped by the UCAS resource profile. It returns SHA-256 plus local_path and file:// URI.

All lifecycle records use the existing hpc_job_record.py directory/schema. Do not create a parallel ledger. BLOCKED and SUBMISSION_UNKNOWN are terminal safety signals for the caller; do not bypass them with SSH/SCP/Slurm calls or a second invocation under the same idempotency key. Keep hpc-project.json and authorization credentials private.


### Multi-engine package boundary

Pipeline engine-specific calls must include a root-level `engine_name` matching `package.calculation_operation`. ORCA and LAMMPS use the repository-owned multi-engine helper while CP2K remains on the established `cp2k.psmp --check` route. For `lammps/22Jul2025`, only `lmp_mpi` is accepted and its `-h` output must explicitly report Installed packages. The backend permits only the probed subset of `MANYBODY`, `REAXFF`, `MOLECULE`, `KSPACE`, `EXTRA-PAIR`, and `ML-IAP`; `ML-MACE`, unknown packages, and packages absent from the probe fail closed. Missing probe evidence is not interpreted as support.

### ORCA Slurm execution

Concurrent ORCA jobs must use the official `orca-6.1.0-openmpi.slurm` template, which isolates scratch by `SLURM_JOB_ID` and propagates the ORCA exit code; bypassing this template with hand-written `.slurm` files that run ORCA in place in the shared GPFS submission directory is prohibited.

## Task routing

### Read-only inspection

For requests to inspect queues, job state, storage, software, or logs, run the minimum targeted remote command and report only relevant output. Read-only inspection does not require a separate confirmation.

Examples:

```powershell
ssh hpc "squeue -u "$USER""
ssh hpc "sacct -X -u "$USER" --format=JobID,JobName,Partition,State,Elapsed,AllocCPUS,MaxRSS,ExitCode"
ssh hpc "tail -n 60 '/absolute/path/to/job.log'"
```

Bound log output. Prefer `tail`, `grep`, `awk`, and targeted `sed` ranges. Do not `cat` multi-gigabyte output files or retrieve trajectory files just to inspect progress.

### Uploading local inputs

When the user explicitly asks to upload or submit a named calculation:

1. Identify the exact local input files and local project root. Do not upload unrelated files, hidden directories, checkpoints, or the entire project by default.
2. Read the project configuration, if present, and resolve its remote project directory.
3. Check the remote destination and available space. Create only the requested project/job directory; never overwrite existing results silently.
4. Transfer the selected files using SCP. Prefer a stable, no-space remote directory path.
5. For Linux-executed scripts (`.sh`, `.bash`, `.slurm`, `.sbatch`), ensure UTF-8 without BOM and LF-only line endings before transfer. The repository enforces this with `.gitattributes`. For files generated or edited outside this repository, create a staging copy and normalize only that copy with `scripts/normalize_slurm.ps1`; never rewrite the user's original file merely to satisfy Linux line endings.
6. Verify every transferred file using SHA-256 on both ends. Use the local `scripts/checksum_manifest.py` for local manifests and remote `sha256sum` for verification.
7. Keep the original local files unchanged.

If `sbatch` reports DOS/CRLF line endings, stop before retrying: normalize the staged local script to LF, re-upload it, recompute and compare SHA-256, then submit once. Do not repeatedly submit a job while troubleshooting line endings.

Typical transfer pattern (replace paths with actual, validated paths):

```powershell
ssh hpc "mkdir -p -- '/hpcdata/home/<slurm-account>/<login-user>/projects/PROJECT/jobs/JOB'"
scp -- "E:\\local-project\\cp2k.inp" "hpc:/hpcdata/home/<slurm-account>/<login-user>/projects/PROJECT/jobs/JOB/"
```

Do not construct shell commands by concatenating untrusted filenames. Quote paths, reject newline-containing paths, and prefer a fixed remote directory plus explicit file list. Do not use recursive transfer unless the user specifically asks for a directory and its contents have been inventoried.

### Slurm submission

All substantial calculations must run through Slurm. Never run CP2K, LAMMPS, ORCA, or other production workloads directly on the login node.

Before submission:
- Confirm the target input and working directory.
- Inspect the software module and executable used by the script.
- Select a partition that exists and is allowed for the locally configured Slurm account.
- Match CPU, memory, GPU, and wall-time requests to the input and user request.
- Use `--account="$SLURM_ACCOUNT"`; the observed account association reports QoS `normal`. Do not hard-code a QoS option unless it is explicitly required by the live configuration.
- Generate a job script in the calculation directory and inspect it before submitting.
- A direct user instruction to submit the specified calculation authorizes submission when the inputs and resource choices are determined. If resource choices materially affect cost, queue time, or feasibility and cannot be inferred safely, ask one focused question or present a concise preview. Do not ask for confirmation repeatedly for routine status checks.

Submit with:

```powershell
ssh hpc "cd '/absolute/remote/job/directory' && sbatch job.slurm"
```

Capture and report the returned Job ID. Record the job ID, project, remote directory, script path, input file hashes, selected module, partition, tasks, memory, wall time, and submission timestamp in a local run record. Do not claim a job was submitted until `sbatch` returns a Job ID.

### Monitoring and diagnosis

Use Slurm as the source of truth:

- Live queue: `squeue -j JOB_ID`
- Full job details: `scontrol show job JOB_ID`
- Allocation state and resource request: `sacct -X -j JOB_ID --format=JobIDRaw,JobName,Partition,State,Elapsed,AllocCPUS,ReqMem,ExitCode`
- Step-level utilization: `sacct -j JOB_ID --format=JobIDRaw,State,Elapsed,AllocCPUS,NTasks,MaxRSS,MaxRSSNode,MaxRSSTask,ExitCode,NodeList` (do not use `-X` for utilization fields)
- Bounded stdout/stderr: `tail -n 80 slurm-JOB_ID.out` and `tail -n 80 slurm-JOB_ID.err`

A job disappearing from `squeue` does not prove success. Check `sacct` and the application log. Distinguish at least PENDING, RUNNING, COMPLETED, FAILED, TIMEOUT, OUT_OF_MEMORY, CANCELLED, and NODE_FAIL where reported. Separate scheduler failure from application-level convergence or input errors.

For CP2K, require independent evidence: a successful Slurm terminal state and exit code, the normal `PROGRAM ENDED AT` marker, expected output artifacts (for example an energy file for MD), and inspection of SCF/convergence warnings. Do not infer scientific validity from scheduler success. Record the actual MD duration and the exact window used for any energy-drift statement.

Do not use early-closing pipelines such as `cp2k.psmp --version | head -n 4` under `set -o pipefail`: the upstream process may receive SIGPIPE and the diagnostic script can fail even though the executable itself is healthy. Redirect verbose output to a temporary file before inspecting a bounded range, or use a reader that consumes the full stream.

### Result retrieval

**Default local destination: the directory containing the primary local input file. Do not create a separate results/output/download directory.**

1. Resolve the primary input file used for the remote calculation (for example, the local `H2O-64.inp`). Set the retrieval destination to that file's parent directory. For the example `F:\\cp2k practical\\UCAS_hpc\\tests\\H2O\\H2O-64.inp`, returned files go directly into `F:\\cp2k practical\\UCAS_hpc\\tests\\H2O\\`.
2. Put selected application outputs, energy summaries, and Slurm stdout/stderr directly in that same directory. Do not create `.hpc-results`, `results`, `output`, or another new local directory unless the user explicitly requests it.
3. If a task has multiple input files in different directories, use the directory of the primary application input (the file passed to CP2K/LAMMPS/ORCA etc.), not the directory of an auxiliary include or coordinate file.
4. If the original local input path is unavailable (for example, a monitoring-only request in a fresh session), consult the saved job record. If it still cannot be resolved, ask for the intended destination instead of creating a directory by guess.
5. Keep large trajectories, restart waves, checkpoints, and raw output on GPFS unless the user requests otherwise.
6. Before downloading, report the selected files and approximate sizes when available.
7. Use SCP for an explicit file list, then verify SHA-256 locally.
8. Never recursively download a whole calculation directory by default.
9. Never overwrite an existing local file silently. If the same basename already exists, compare SHA-256 first. If identical, skip the download and report that it is already present. If different, preserve the existing file and download the remote copy under a collision-safe name in the same input directory (for example, `H2O-64.172047.out`).

## Windows-to-Linux line endings

Git repository scripts use `.gitattributes` rules that force LF checkout for shell and Slurm files. Still verify files created by editors or copied from elsewhere. Use a staging copy and:

```powershell
.\\.agents\\skills\\hpc-remote-workflow\\scripts\\normalize_slurm.ps1 -Path ".\\.hpc-staging\\job.slurm"
```

This helper writes UTF-8 without BOM and LF-only line endings. Recalculate SHA-256 after normalization because the file bytes have changed. Never compare a pre-normalization hash with the uploaded file's hash.

## UCAS HPC environment facts

- Login endpoint, port, username, and jump-host details are account-specific and intentionally kept in the local SSH configuration.
- Linux username and Slurm allocation account are account-specific; resolve them from local configuration. The observed QoS association was `normal`.
- Home: `/hpcdata/home/<slurm-account>/<login-user>`.
- Shared storage: GPFS mounted at `/hpcdata`; a previous cluster-wide report showed 950 TB total and 741 TB available at that time. This is not the user's quota.
- Slurm: 24.05.6.
- Partitions: `node` (default), `fat`, `gpu`.
- Hardware: each normal node is configured as 192 CPU cores and 500000 MB; `fat01` has 224 CPU cores and 4120000 MB; `gpu01` has 128 CPU cores, 1030000 MB, and 8 `gpu:l20` GRES.
- Live node allocations change. Query `sinfo` / `scontrol` before choosing resources.
- Partition account ACLs are site-specific and may change; query live partition configuration before use.

## Software environment

The administrator's module files are in:

```bash
/public/env/modules/apps
/public/env/modules/tools
```

For non-interactive SSH and batch scripts, initialize Modules and add these paths explicitly:

```bash
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
```

The first runtime-validated software environment is `cp2k/2025.2-openmpi`. It provides CP2K 2025.2, GCC 14.3.0, OpenMPI 5.0.8, and PLUMED 2.9.3. Its build reports `plumed2` support and `CP2K_TOOLCHAIN_OPTIONS=--install-all --with-openmpi --enable-cuda=no --with-deepmd=no`. Treat this as a CPU/MPI build, not a GPU-enabled executable. Do not mix its bundled GCC/OpenMPI runtime with unrelated compiler or MPI modules.

Other module names are catalogued in [software-catalog.md](references/software-catalog.md), but must be runtime-checked before being described as validated.

## Safety boundaries

- Read-only queries and bounded log inspection are autonomous.
- Upload only user-selected inputs. Do not overwrite remote files or results without explicit permission.
- Do not delete remote files, clean project directories, cancel jobs, or alter permissions outside the user's requested setup without explicit permission.
- Do not change SSH server settings, `authorized_keys`, or account configuration as part of normal job operations.
- Do not execute commands copied from public example directories without auditing them. Some examples contain obsolete partitions, old module names, or other users' Slurm accounts.
- Do not install software globally or modify administrator-owned `/public/software`.
- Do not assume personal GPFS quota is unlimited; quota tooling was not available in the observed login environment.
- Do not infer GPU support from the GPU partition. Verify the exact application build and runtime on an allocated GPU node.
- Never expose private keys, passwords, or tokens.

## Project configuration

Create a project-local `hpc-project.json` from [hpc-project.example.json](templates/project-config/hpc-project.example.json). Treat local paths as workstation-specific and do not commit private or sensitive project data.

If the remote base directory has not been agreed, do not invent one silently. Ask the user once for the preferred project root or use a clearly reported proposed default under their Home directory.

## Current implementation limits

This release provides operational guidance, remote discovery/status helpers, a project configuration template, a CP2K Slurm template, and a batch smoke suite for several installed applications. It does not automatically infer optimal production resources, install software, or guarantee performance. Smoke-test success only validates a minimal launch path; adapt resources and scientific settings to each real calculation.

 
## Batch software smoke validation

When asked to run or revalidate the software smoke suite, use the bundled tests/software-smoke/README.md and manifest.tsv. The installer copies the suite into the installed Skill directory. Batch all eligible NOT_RUN/READY cases together.

1. Read final_status in manifest.tsv and the latest validation report. PASS cases are already validated and must not be repeated during routine use. BLOCKED cases are skipped until their missing inputs or authorization are supplied.
2. Run scripts/software_module_inventory.sh over SSH only if module files or environment paths may have changed. This is a read-only preflight.
3. Submit only eligible NOT_RUN/READY cases whose module, executable, inputs, and license/access checks all pass. The 2026-11-10 first batch already passed CP2K (Job 172047), LAMMPS (172073), ORCA (172080), GROMACS (172081), R (172076), Gaussian (172077), and QE (172078). Do not resubmit these unless the software build/input changed or the user requests regression.
4. AMBER requires matching topology/coordinates and force-field provenance; NAMD requires matching PSF/PDB/parameters; VASP requires user-authorized POTCAR and valid access; WRF requires a complete case and meteorological data. Do not submit tests that are known to lack required inputs. GUI modules are not batch jobs.
5. Use the locally configured Slurm account and a live-valid CPU partition for CPU examples. Keep each job in a unique remote directory, use the minimal resources in its script, and never run a calculation on the login node.
6. Stage only explicitly required files. Normalize staged Slurm scripts to UTF-8/LF and verify SHA-256 before submission. Do not overwrite existing remote data.
7. Submit eligible jobs independently. Record every returned Job ID, synchronize scheduler records, and verify both Slurm terminal state and application-specific success markers.
8. Retrieve only small result files and logs beside the primary local input, using the existing hash/conflict policy.
9. Update manifest.tsv and the validation record with PASS/FAIL/BLOCKED evidence. A passing case stays unchanged; diagnose and rerun only a failed or explicitly requested regression case.

The smoke suite verifies basic execution and transfer paths only. It does not establish scientific convergence, production performance, MPI scaling, GPU use, or optimal production resource settings.

## Advanced run management, resource review, and GPU checks

Read the advanced-operations.md reference when preparing real production jobs or diagnosing failures.

- After sbatch returns a Job ID, create a local record with scripts/hpc_job_record.py. Store it inside the installed Skill at .agents/skills/hpc-remote-workflow/.hpc/job-records/; its nested .gitignore keeps local paths and operational metadata out of Git. Record exact input/script SHA-256 hashes, software/module, workload class, remote directory, and requested resources. When registering returned result files with --result, the helper stores their local path, size, and SHA-256.
- The record helper defaults to --purpose smoke. Use --purpose production explicitly and only for real scientific work. Assign a meaningful, repeatable --workload-class; do not mix unrelated calculations under one label.
- After creating a record, use `python scripts/hpc_job_record.py sync --project-root "<workspace>" --job-id JOB_ID --connection-alias hpc` to retrieve allocation state and step-level utilization from Slurm over SSH. If sacct has not indexed the Job ID yet, retry the read-only sync later. Then inspect the application log and use `update --application-ok yes/no` with the observed marker. A job is PASS only when Slurm is COMPLETED, ExitCode is 0:0, and the application-specific normal-termination check is true.
- Use scripts/hpc_resource_advisor.py only when matching successful production records exist. It excludes smoke/benchmark runs, does not infer resources for an unseen workload, and never changes scripts or submits jobs. For MPI jobs, do not derive total job memory from per-task MaxRSS; record a verified aggregate whole-job peak or leave memory estimation unavailable.
- Use scripts/hpc_job_diagnose.sh JOB_ID LOG... for bounded, read-only triage of one job and explicitly named logs. Fix the responsible layer and rerun only failed work; do not automatically increase resources or repeat numerical failures without diagnosis.
- GPU capability has three evidence levels: device visible in an allocated GPU job, relevant application build feature present, and a representative application log proving it actually used the GPU. Only the third is an application GPU PASS. The optional templates/slurm/gpu-capability-probe.slurm consumes one L20 allocation; submit it only when the user explicitly requests GPU probing. The known CP2K OpenMPI module remains CPU-only.
- To run local helper unit tests after syncing, use: python -m unittest discover -s tests/unit -v. These tests do not require an HPC job.

For accounting, use sacct -X only for allocation state/request summaries. Query without -X to include step-level utilization. Slurm documents that utilization values can be zero when job steps are excluded, and MaxRSS is the maximum resident memory of a task, not necessarily total MPI job memory.

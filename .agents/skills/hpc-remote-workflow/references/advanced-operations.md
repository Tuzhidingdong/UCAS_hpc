# Advanced HPC operations

This layer adds per-job run history, evidence-based resource review, targeted failure triage, and staged GPU capability checks. It does not automate scientific choices or silently change a submitted job.

## 1. Per-job local record

After sbatch returns a real Job ID, create one record using the installed helper. Set the account locally through UCAS_HPC_ACCOUNT or pass --account explicitly; no account identifier is stored in this shared example. The helper defaults to purpose=smoke deliberately; specify --purpose production explicitly for a real scientific run. Example:

    python <skill-root>/scripts/hpc_job_record.py create --project-root "F:\path\to\project" --job-id 123456 --software CP2K --module cp2k/2025.2-openmpi --purpose production --workload-class cp2k-water-64-aimd --primary-input "input\H2O-64.inp" --input "input\BASIS_MOLOPT" --script "input\job.slurm" --remote-dir "/hpcdata/home/<slurm-account>/<login-user>/projects/my-project/jobs/123456" --account "$UCAS_HPC_ACCOUNT" --partition node --nodes 1 --ntasks 8 --cpus-per-task 1 --mem 16G --time 00:30:00

Use a stable workload-class label for meaningfully comparable tasks. Encode important workload identity (software/module, system scale, method/task type, and relevant model settings). Do not use a generic label such as "cp2k" for unrelated calculations.

After submission, synchronize scheduler facts from the existing SSH alias instead of manually copying sacct fields:

    python <skill-root>/scripts/hpc_job_record.py sync --project-root "F:\path\to\project" --job-id 123456 --connection-alias hpc

The sync command makes two read-only sacct queries: an allocation-only state/exit-code query and a step-level utilization query. It updates state, elapsed time, node list, and the largest reported per-task MaxRSS. If sacct has not indexed the job yet, it reports that condition without changing the record; rerun sync after accounting becomes available.

Sync deliberately does not mark application success. After inspecting the application's normal-termination marker and required output artifacts, record that independent check:

    python <skill-root>/scripts/hpc_job_record.py update --project-root "F:\path\to\project" --job-id 123456 --application-ok yes --marker "PROGRAM ENDED AT" --stdout "input\slurm-123456.out" --stderr "input\slurm-123456.err" --result "input\H2O-64.out"

Use --application-ok no when the application failed, or leave the marker unknown until the log has been checked. Never infer application success from Slurm COMPLETED alone.

Records are saved under <project-root>/.agents/skills/hpc-remote-workflow/.hpc/job-records/. They are local operational metadata, not calculation outputs. The nested .gitignore in the installed Skill keeps this ledger out of Git. Each explicitly named retrieved result is also stored with its local path, byte size, and SHA-256. The list command shows the ledger; show prints one JSON record.

A run is marked PASS only when all three conditions are recorded: Slurm state COMPLETED, exit code 0:0, and application normal-termination check yes. A successful sbatch response alone is not a PASS.

## 2. Evidence-based resource recommendations

The resource advisor uses only successful production records matching the exact software, module, and workload-class. Smoke tests and benchmarks are excluded because their small inputs are not representative of production.

Example:

    python <skill-root>/scripts/hpc_resource_advisor.py --project-root "F:\path\to\project" --software CP2K --module cp2k/2025.2-openmpi --workload-class cp2k-water-64-aimd

Rules:
- If there is no matching production history, it returns INSUFFICIENT_EVIDENCE; the Agent must not invent a resource estimate.
- It uses the latest successful run's node/task/thread/GRES layout only as a starting reference, not as an optimized choice.
- Wall time is based on the maximum measured elapsed time for matching runs with a configurable margin (default 1.5).
- Memory can be estimated from a verified whole-job peak recorded with source sacct:TRESUsageInMax or site-monitoring, or from MaxRSS only when every matching reference is a single-task, single-node job. For multi-task MPI jobs, MaxRSS is the maximum RSS of one task, not the total job memory. If any matching reference lacks a usable aggregate memory observation, the advisor withholds a numeric total-memory estimate.
- Default margins are 1.30 for measured memory and 1.50 for elapsed time. They can be changed on the command line.
- The output is advisory. It never edits SBATCH directives or submits a modified job.

Slurm accounting note: use allocation-only sacct -X for a clean state/exit-code summary, but query step records without -X when collecting resource utilization. Slurm documents that utilization values can be zero when job steps are omitted. MaxRSS is the maximum resident set size of a task, not automatically the sum across MPI ranks. See the sacct field documentation (https://slurm.schedmd.com/sacct.html) and Slurm accounting guide (https://slurm.schedmd.com/accounting.html).

## 3. Targeted failure diagnosis

On the cluster, run the read-only helper for a specific job and explicit log paths:

    scripts/hpc_job_diagnose.sh 123456 slurm-123456.out slurm-123456.err application.out

It reports allocation state separately from step-level utilization, then scans only the named logs for a bounded list of common failure/completion patterns. It does not scan directories, alter files, cancel jobs, or resubmit work.

Classify the result before fixing anything:
- Scheduler/resource: OUT_OF_MEMORY, TIMEOUT, NODE_FAIL, or preemption.
- Environment/launch: module load, missing executable/library, MPI/PMIx/UCX startup errors.
- Input/dependency: missing file, invalid path, inaccessible pseudopotential/force-field file.
- Application: parser/runtime error, SCF or other convergence failure.
- Scientific review: scheduler and application may both finish normally while the requested scientific outcome is still invalid.

Fix the smallest responsible layer and rerun only the failed job. Never automatically retry OOM, timeout, or numerical non-convergence with a larger resource request without reviewing the cause.

## 4. GPU capability ladder

GPU capability has three separate evidence levels:

1. Device visible: a job allocated on gpu can see the L20 using nvidia-smi.
2. Application build support: the installed binary reports the relevant CUDA/SYCL/GPU/KOKKOS feature.
3. Application uses the GPU: a representative calculation explicitly reports GPU detection and work placement in its own log.

Only level 3 demonstrates actual application GPU use. A GPU partition or an nvidia-smi listing alone is not enough.

A read-only build/device probe is provided in scripts/hpc_gpu_build_probe.sh. The optional templates/slurm/gpu-capability-probe.slurm requests one L20 for five minutes and runs the probe; submitting this template consumes a GPU allocation and must be explicitly requested. It does not run a production calculation. Stage hpc_gpu_build_probe.sh beside the Slurm script in its unique remote directory.

The known CP2K module cp2k/2025.2-openmpi is CUDA-disabled (--enable-cuda=no) and must be classified CPU-only. The cp2k/2025.2-oneapi variant is included as a separate build candidate in the probe, but it is not GPU-capable until its own flags and runtime behavior prove that. No application GPU use has yet been validated. CP2K GPU support is a build-time feature; the official documentation describes enabling it with CUDA/HIP build options. LAMMPS GPU acceleration requires its GPU or KOKKOS packages to be built and selected. GROMACS requires a GPU-capable build and runtime device detection. See the CP2K accelerator build guide (https://manual.cp2k.org/cp2k-2025_1-branch/getting-started/build-from-source.html), LAMMPS accelerator packages (https://docs.lammps.org/Speed_packages.html), and GROMACS 2025.4 documentation (https://manual.gromacs.org/documentation/2025.4/).

## 5. Operational loop

For each production task:

1. Inspect the input and explicit dependencies locally.
2. Read live partition/account limits and inspect the module/executable.
3. If a matching successful production workload exists, consult the resource advisor; otherwise present a conservative preview rather than inventing a number.
4. Prepare and inspect the Slurm script, stage a unique remote directory, and verify SHA-256.
5. Submit only when the user has requested execution and resource parameters are determined.
6. Create the local job record after receiving the Job ID.
7. Monitor with bounded queries. For completed jobs, query both allocation state and step-level utilization.
8. Diagnose failures from specific logs; fix and rerun only the failed case.
9. Retrieve selected files beside the primary local input, respecting hash conflicts.
10. Update the job record and keep successful runs as the evidence base for later resource advice.

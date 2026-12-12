# Slurm and storage operating rules

## Current scheduler profile

- Slurm version: 24.05.6.
- User and Slurm account identifiers are intentionally omitted; read them from the local site configuration.
- QoS observed: `normal`.
- Default partition: `node`.
- Partitions discovered: `node`, `fat`, `gpu`.

| Partition | Configured resources | Account policy |
|---|---|---|
| `node` | 10 nodes, 192 CPUs and 500000 MB per node | ALL accounts |
| `fat` | 1 node, 224 CPUs and 4120000 MB | site-specific; verify live |
| `gpu` | 1 node, 128 CPUs, 1030000 MB, 8 × `gpu:l20` | site-specific; verify live |

These are configured resources, not a promise of immediate availability. Use `sinfo` and `scontrol show node` at submission time. Avoid basing a job request on a node's previously observed transient allocation.

## Partition selection

- `node`: general CPU workloads and first choice when no special memory/GPU requirement exists.
- `fat`: consider only when a calculation genuinely requires high memory; request a realistic amount and verify account/QoS limits.
- `gpu`: request only for an application build that demonstrably supports the available L20 GPUs. The validated CP2K OpenMPI build is CUDA-disabled and must not be treated as a GPU executable.
- Do not use historical example partitions `batch` or `8336c`; they were not present in the current partition list.

## Submission record

For every submitted job, keep a local machine-readable record containing:
- Job ID and submission timestamp.
- Local project root and remote calculation directory.
- Exact input file paths and SHA-256 digests.
- Job script path and digest.
- Account, partition, QoS if explicitly set, nodes, tasks, CPUs per task, memory, wall time, and GPU request if any.
- Application module and executable path.
- Current state and last checked timestamp.

Do not infer success from a successful `sbatch` response. Follow the Job ID through `squeue` and `sacct`, then inspect application output.

## Useful commands

```bash
# Queue for the user
squeue -u "$USER"

# Detailed live job record
scontrol show job JOB_ID

# Accounting, including terminal state
sacct -X -j JOB_ID --format=JobID,JobName,Partition,State,Elapsed,AllocCPUS,MaxRSS,ExitCode

# Current partition/node view
sinfo -o '%P %a %l %D %C'
sinfo -N -o '%N %P %t %c %m %G'
```

## Storage policy

- Shared GPFS mount: `/hpcdata`.
- User Home: `/hpcdata/home/<slurm-account>/<login-user>`.
- A cluster-wide report showed 950 TB total and 741 TB available at the time of measurement. This is not a personal quota.
- Personal quota remains unknown. Do not describe storage as unlimited.
- Do not assume `/tmp` is shared, persistent, or suitable for large calculation output.
- Store active project data in a clearly named project/job directory under a location agreed with the user.
- Keep raw outputs and large trajectories on the cluster unless local retrieval is necessary.
- Retrieve only selected summaries, logs, energies, coordinate excerpts, or other specifically requested outputs.

## Local result destination

- Default destination for retrieved files is the parent directory of the **primary local application input** (for example, the directory containing `H2O-64.inp`).
- Return selected CP2K outputs, energy files, and Slurm stdout/stderr directly beside that input. Do not create a new local results/output/download directory unless the user explicitly asks.
- If there are multiple inputs in different locations, use the directory of the main input passed to the application, not an auxiliary include/coordinate file.
- If the primary input's original local path is unavailable, use the saved job record. If still unknown, ask for the destination rather than inventing a new folder.
- Never silently overwrite a local file. If the target filename already exists, compare SHA-256: skip if identical; if different, preserve the existing file and use a collision-safe filename (for example, `H2O-64.172047.out`) in the same input directory.
- Continue to retrieve only explicitly selected, reasonably sized files. Large trajectories and restart data remain on GPFS by default.

## Default Slurm template interpretation

The CP2K template in this repository is a starting point, not an optimized recommendation. It uses one `node` node, 48 MPI tasks, one OpenMP thread per task, 120 GB requested memory, and 24 hours as a conservative example layout. The actual request must be adapted to the system size, CP2K input, expected memory, desired wall time, and live policy. Never silently increase resource requests to the node maximum.

A job submission is allowed when the user has explicitly requested submission and the inputs, destination, and resource request are determined. Otherwise prepare a preview. Deleting files, overwriting outputs, and cancelling jobs always require explicit authorization.

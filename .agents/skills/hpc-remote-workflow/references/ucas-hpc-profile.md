# UCAS HPC profile

This file records non-personal cluster characteristics observed during live inspection. Dynamic availability and account permissions must be checked again before a job is submitted.

## Connection

The local OpenSSH alias used by the workflow is `hpc`. The login hostname, network address, SSH port, login username, jump-host alias, and exact home directory are intentionally omitted from this public repository. Keep those values in the workstation's private OpenSSH configuration and local project configuration.

Authentication uses SSH public-key authentication. Private key material must never be stored in this repository or reproduced in diagnostics.

Expected local check:

```powershell
ssh hpc "hostname; whoami; pwd"
```

Confirm the returned identity and home directory against the values configured privately on the workstation.

## Slurm association

The Linux login user, Slurm account, and QoS association are user/site-specific and are intentionally not published here. Query the live association before submitting:

```bash
sacctmgr -nP show assoc user="$USER" format=User,Account,Partition,QOS
```

Pass the locally configured Slurm account explicitly in job submissions. Do not hard-code account or QoS names into shared scripts.

## Partitions and configured node hardware

The observed `sinfo` and `scontrol show partition` output reported:

| Partition | Nodes | Configured CPU count | Configured memory | GRES |
|---|---:|---:|---:|---|
| `node` (default) | 10 | 1920 total; 192 per node | 5,000,000 MB total; 500,000 MB per node | none reported |
| `fat` | 1 | 224 | 4,120,000 MB | none reported |
| `gpu` | 1 | 128 | 1,030,000 MB | 8 × `gpu:l20` |

Account ACLs are site-specific and are not published here. Query live partition configuration before selecting a partition.

Representative node details:
- `node01`: 192 CPUs, 500000 MB configured memory; availability at inspection time was transient.
- `fat01`: 224 CPUs, 4120000 MB configured memory.
- `gpu01`: 128 CPUs, 1030000 MB configured memory, `gpu:l20:8`.

All live availability and node states change. Always query `sinfo`, `scontrol`, and queue/accounting information immediately before choosing resources.

## Storage

- Shared GPFS mount: `/hpcdata`.
- The cluster-wide storage report is time-sensitive and is not a statement of personal quota.
- Exact user Home paths are intentionally omitted. Resolve the correct path from the authenticated session and private project configuration.
- Personal quota must be checked separately. Do not describe cluster-wide free space as an individual quota.
- Do not assume `/tmp` is shared, persistent, or suitable for large calculation output.

## Site guidance supplied by the administrator

The administrator stated that the platform:
- is accessible from the campus network;
- uses Slurm scheduling;
- supports non-interactive CLI and script-based job submission;
- allows users to install and configure their own software environments.

The jump-host route and cluster endpoint are account-specific and remain in the workstation's private SSH configuration.

## Commands for fresh discovery

```bash
hostname
whoami
pwd
sinfo -o '%P %a %l %D %C'
sinfo -N -o '%N %P %t %c %m %G'
sacctmgr -nP show assoc user="$USER" format=User,Account,Partition,QOS
df -h "$HOME"
squeue -u "$USER"
```

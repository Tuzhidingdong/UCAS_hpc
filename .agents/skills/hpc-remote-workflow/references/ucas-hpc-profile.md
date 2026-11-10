# UCAS HPC profile

This file records facts verified by the project owner during live SSH inspection on 2026-11-10 (Asia/Singapore). Dynamic availability must be queried again before a job is submitted.

## Connection

| Item | Verified value |
|---|---|
| Local SSH alias | `hpc` |
| Login host | `172.17.1.6` |
| SSH port | `10022` |
| Login username | `clwang01` |
| Jump host alias | `master` |
| Authentication | Windows Ed25519 public-key authentication |
| Login hostname | `login` |
| Home | `/hpcdata/home/research/clwang01` |

The workstation's SSH config has a `Host hpc` entry with `ProxyJump master`. The private key is local to the workstation and must never be stored in this repository. Do not reproduce private key material in diagnostics.

Expected local check:

```powershell
ssh hpc "hostname; whoami; pwd"
```

Expected identity: `login`, `clwang01`, and `/hpcdata/home/research/clwang01`.

## Slurm association

A live query returned:

```text
clwang01|research||normal
```

Therefore:
- Linux login user: `clwang01`
- Slurm account: `research`
- Partition field in the association output was empty.
- QoS: `normal`

Use `--account=research` for jobs. The default QoS was reported as `normal`; do not add `--qos=normal` unless the live site configuration or a submission error requires it.

## Partitions and configured node hardware

The observed `sinfo` and `scontrol show partition` output reported:

| Partition | Nodes | Configured CPU count | Configured memory | GRES | Account ACL |
|---|---:|---:|---:|---|---|
| `node` (default) | 10 | 1920 total; 192 per node | 5,000,000 MB total; 500,000 MB per node | none reported | ALL |
| `fat` | 1 | 224 | 4,120,000 MB | none reported | research, reno, test |
| `gpu` | 1 | 128 | 1,030,000 MB | 8 × `gpu:l20` | research, reno, test |

Representative node details:
- `node01`: 192 CPUs, 500000 MB configured memory; at inspection time it was fully CPU-allocated. This is a transient state, not a fixed property of the partition.
- `fat01`: 224 CPUs, 4120000 MB configured memory; at inspection time it was `IDLE+PLANNED`.
- `gpu01`: 128 CPUs, 1030000 MB configured memory, `gpu:l20:8`; at inspection time all 8 GPUs were allocated.

All live availability and node states change. Always query `sinfo`, `scontrol`, and queue/accounting information immediately before choosing resources.

## Storage

- `/hpcdata` is mounted as GPFS (`ipfs_hpc`).
- A cluster-wide `df -h` report at inspection time showed 950 TB total, 210 TB used, 741 TB available (rounded output).
- User Home is under `/hpcdata/home/research/clwang01`.
- The personal quota was not established. `quota -s` produced no output, `quota -sv` reported an unsupported output-format unit, and `mmlsquota` was unavailable on the login node.
- Do not treat cluster-wide free space as personal quota.
- `/tmp` was on the login node's root filesystem (434 GB total in the observed output); do not assume it is shared across compute nodes or suitable for persistent job data.

## Site guidance supplied by the administrator

The administrator stated that the platform:
- is currently accessible only from the campus network;
- uses Slurm scheduling;
- supports non-interactive CLI and script-based job submission;
- allows users to install and configure their own software environments.

The public jump-host route is being used from the user's workstation. The cluster endpoint itself is a private campus-network address, reached through `master`.

## Commands for fresh discovery

```bash
hostname
whoami
pwd
sinfo -o '%P %a %l %D %C'
sinfo -N -o '%N %P %t %c %m %G'
sacctmgr -nP show assoc user=clwang01 format=User,Account,Partition,QOS
df -h "$HOME"
squeue -u clwang01
```

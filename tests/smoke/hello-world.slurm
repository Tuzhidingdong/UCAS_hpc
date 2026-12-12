#!/usr/bin/env bash
#SBATCH --job-name=ucas-hpc-smoke
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=00:05:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail

echo "=== UCAS HPC SMOKE TEST ==="
echo "timestamp=$(date --iso-8601=seconds)"
echo "hostname=$(hostname)"
echo "user=$(id -un)"
echo "job_id=${SLURM_JOB_ID:-unknown}"
echo "job_partition=${SLURM_JOB_PARTITION:-unknown}"
echo "job_submit_dir=${SLURM_SUBMIT_DIR:-unknown}"
echo "cpus_per_task=${SLURM_CPUS_PER_TASK:-unknown}"

PAYLOAD="${SLURM_SUBMIT_DIR:?}/payload.txt"
if [[ ! -r "$PAYLOAD" ]]; then
    echo "ERROR: uploaded payload is missing or unreadable: $PAYLOAD" >&2
    exit 2
fi

echo "=== UPLOADED PAYLOAD CHECKSUM ==="
sha256sum "$PAYLOAD"
echo "=== SHORT COMPUTE ALLOCATION TEST ==="
sleep 5
echo "SMOKE_TEST_OK"

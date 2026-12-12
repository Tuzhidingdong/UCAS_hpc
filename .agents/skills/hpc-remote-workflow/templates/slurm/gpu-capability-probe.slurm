#!/usr/bin/env bash
#SBATCH --job-name=gpu-capability-probe
#SBATCH --partition=gpu
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=8G
#SBATCH --gres=gpu:l20:1
#SBATCH --time=00:05:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
PROBE_SCRIPT="$PWD/hpc_gpu_build_probe.sh"
[[ -r "$PROBE_SCRIPT" ]] || { echo "ERROR: stage hpc_gpu_build_probe.sh beside this script" >&2; exit 2; }
bash "$PROBE_SCRIPT" all

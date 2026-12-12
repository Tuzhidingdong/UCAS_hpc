#!/usr/bin/env bash
#SBATCH --job-name=cp2k
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=48
#SBATCH --cpus-per-task=1
#SBATCH --mem=120G
#SBATCH --time=24:00:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

# Starting template only. Adapt tasks, memory, wall time, and OpenMP layout
# to the actual CP2K system and current Slurm policy before submission.

set -euo pipefail

source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module load cp2k/2025.2-openmpi

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"

INPUT="${1:-cp2k.inp}"
OUTPUT="${2:-cp2k.out}"

if [[ ! -r "$INPUT" ]]; then
    echo "ERROR: CP2K input file is not readable: $INPUT" >&2
    exit 2
fi

export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
export OMP_PLACES=cores
export OMP_PROC_BIND=close

echo "Job ID: ${SLURM_JOB_ID:-unknown}"
echo "Node list: ${SLURM_JOB_NODELIST:-unknown}"
echo "MPI tasks: ${SLURM_NTASKS:-unknown}"
echo "OpenMP threads per task: $OMP_NUM_THREADS"
echo "CP2K executable: $(command -v cp2k.psmp)"
echo "CP2K module: cp2k/2025.2-openmpi"
echo "PLUMED version: ${PLUMED_VER:-not-reported}"

# This module's validated build uses OpenMPI 5.0.8. Keep its runtime together.
# The launch pattern follows the cluster's MPI-style CP2K examples.
mpirun -np "${SLURM_NTASKS:?SLURM_NTASKS is not set}" \
    cp2k.psmp -i "$INPUT" -o "$OUTPUT"

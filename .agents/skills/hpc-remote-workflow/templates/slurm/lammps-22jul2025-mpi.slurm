#!/usr/bin/env bash
#SBATCH --job-name=lammps
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=16
#SBATCH --cpus-per-task=1
#SBATCH --mem=16G
#SBATCH --time=02:00:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

# Render @@LAMMPS_MODULE@@ from hpc-project.json software.preferred_modules.lammps.
set -euo pipefail

source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
# The 22Jul2025 module uses the UCAS oneAPI 2025.2 module stack.
module use /public/software/oneapi-2025.2/modulefiles
module load @@LAMMPS_MODULE@@

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
INPUT="${1:-in.lammps}"
[[ -r "$INPUT" ]] || { echo "ERROR: LAMMPS input is not readable: $INPUT" >&2; exit 2; }
[[ -r structure.data ]] || { echo "ERROR: structure.data is missing" >&2; exit 2; }

LMP_BIN="$(command -v lmp_mpi || command -v lmp || true)"
[[ -n "$LMP_BIN" ]] || { echo "ERROR: lmp_mpi/lmp is unavailable after module load" >&2; exit 10; }
LMP_BIN="$(readlink -f -- "$LMP_BIN")"
[[ "$LMP_BIN" = /* && -x "$LMP_BIN" ]] || { echo "ERROR: LAMMPS executable path is invalid" >&2; exit 10; }

export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
export OMP_PLACES=cores
export OMP_PROC_BIND=close

echo "LAMMPS executable: $LMP_BIN"
echo "LAMMPS module: @@LAMMPS_MODULE@@"
command -v mpirun >/dev/null 2>&1 || { echo "ERROR: mpirun is unavailable after module load" >&2; exit 10; }
mpirun -np "${SLURM_NTASKS:?SLURM_NTASKS is not set}" "$LMP_BIN" -in "$INPUT"

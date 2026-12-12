#!/usr/bin/env bash
#SBATCH --job-name=lammps-smoke
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=2G
#SBATCH --time=00:05:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module use /public/software/oneapi-2025.2/modulefiles
module load lammps/22Jul2025

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
LMP_BIN="$(command -v lmp_mpi || command -v lmp || true)"
if [[ -z "$LMP_BIN" ]]; then
    echo "ERROR: neither lmp_mpi nor lmp is available after loading lammps/22Jul2025" >&2
    exit 10
fi
[[ -r in.melt ]] || { echo "ERROR: in.melt is missing" >&2; exit 11; }

echo "LAMMPS executable: $LMP_BIN"
echo "LAMMPS module: lammps/22Jul2025"
"$LMP_BIN" -in in.melt -log log.lammps.smoke

grep -q "Loop time of" log.lammps.smoke || {
    echo "ERROR: expected LAMMPS completion marker not found" >&2
    exit 12
}
echo "LAMMPS_SMOKE_OK"

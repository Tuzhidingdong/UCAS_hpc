#!/usr/bin/env bash
#SBATCH --job-name=gromacs-smoke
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
module load gromacs/2025.4-openmpi

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
GMX_BIN="$(command -v gmx_mpi || command -v gmx || true)"
if [[ -z "$GMX_BIN" ]]; then
    echo "ERROR: neither gmx_mpi nor gmx is available after loading gromacs/2025.4-openmpi" >&2
    exit 10
fi
for f in argon.gro argon.top argon.mdp; do
    [[ -r "$f" ]] || { echo "ERROR: required input missing: $f" >&2; exit 11; }
done

echo "GROMACS executable: $GMX_BIN"
echo "GROMACS module: gromacs/2025.4-openmpi"
"$GMX_BIN" grompp -f argon.mdp -c argon.gro -p argon.top -o argon.tpr
"$GMX_BIN" mdrun -s argon.tpr -deffnm argon -ntomp 1

grep -q "Finished mdrun" argon.log || {
    echo "ERROR: GROMACS completion marker not found in argon.log" >&2
    exit 12
}
echo "GROMACS_SMOKE_OK"

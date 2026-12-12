#!/usr/bin/env bash
#SBATCH --job-name=gaussian-smoke
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=2G
#SBATCH --time=00:10:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module load gaussian/g16

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
G16_BIN="$(command -v g16 || true)"
if [[ -z "$G16_BIN" ]]; then
    echo "ERROR: g16 executable not found after loading gaussian/g16" >&2
    exit 10
fi
[[ -r h2.com ]] || { echo "ERROR: h2.com is missing" >&2; exit 11; }

# Keep Gaussian scratch in this job's unique remote working directory.
# It is deliberately not deleted automatically.
export GAUSS_SCRDIR="$PWD/gaussian-scratch-${SLURM_JOB_ID:?}"
mkdir -p "$GAUSS_SCRDIR"

echo "Gaussian executable: $G16_BIN"
echo "Gaussian module: gaussian/g16"
"$G16_BIN" < h2.com > h2.log

grep -q "Normal termination of Gaussian" h2.log || {
    echo "ERROR: Gaussian normal-termination marker not found" >&2
    exit 12
}
echo "GAUSSIAN_SMOKE_OK"

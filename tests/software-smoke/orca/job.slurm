#!/usr/bin/env bash
#SBATCH --job-name=orca-smoke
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
module load orca/6.1.0

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
ORCA_BIN="$(command -v orca || true)"
if [[ -z "$ORCA_BIN" ]]; then
    echo "ERROR: orca executable not found after loading orca/6.1.0" >&2
    exit 10
fi
[[ -r h2.inp ]] || { echo "ERROR: h2.inp is missing" >&2; exit 11; }
export OMP_NUM_THREADS=1

echo "ORCA executable: $ORCA_BIN"
echo "ORCA module: orca/6.1.0"
"$ORCA_BIN" h2.inp > h2.out

grep -q "ORCA TERMINATED NORMALLY" h2.out || {
    echo "ERROR: ORCA normal-termination marker not found" >&2
    exit 12
}
echo "ORCA_SMOKE_OK"

#!/usr/bin/env bash
#SBATCH --job-name=R-smoke
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=1G
#SBATCH --time=00:03:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

set -euo pipefail
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module load R/4.5.3

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
R_BIN="$(command -v Rscript || true)"
if [[ -z "$R_BIN" ]]; then
    echo "ERROR: Rscript not found after loading R/4.5.3" >&2
    exit 10
fi
[[ -r hello.R ]] || { echo "ERROR: hello.R is missing" >&2; exit 11; }

echo "Rscript executable: $R_BIN"
"$R_BIN" hello.R > r-smoke.log
grep -q "R_SMOKE_OK" r-smoke.log
[[ -s r-smoke-result.tsv ]]
echo "R_SMOKE_JOB_OK"

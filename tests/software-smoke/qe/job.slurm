#!/usr/bin/env bash
#SBATCH --job-name=qe-smoke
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
module use /public/software/oneapi-2025.2/modulefiles
module load qe/7.5

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
PW_BIN="$(command -v pw.x || true)"
if [[ -z "$PW_BIN" ]]; then
    echo "ERROR: pw.x not found after loading qe/7.5" >&2
    exit 10
fi
[[ -r si.scf.in ]] || { echo "ERROR: si.scf.in is missing" >&2; exit 11; }
[[ -r Si.pz-vbc.UPF ]] || {
    echo "QE_SMOKE_BLOCKED: official Si.pz-vbc.UPF is not present; do not fetch or substitute a pseudopotential automatically." >&2
    exit 20
}

# A unique scratch subdirectory per Slurm job; no pre-existing directory is cleaned.
QE_TMP="$PWD/qe_tmp-${SLURM_JOB_ID:?}"
mkdir -p "$QE_TMP"
sed "s#outdir = './qe_tmp'#outdir = '$QE_TMP'#" si.scf.in > "si.scf.$SLURM_JOB_ID.in"

echo "Quantum ESPRESSO executable: $PW_BIN"
echo "QE module: qe/7.5"
"$PW_BIN" -in "si.scf.$SLURM_JOB_ID.in" > "si.scf.$SLURM_JOB_ID.out"

grep -q "JOB DONE." "si.scf.$SLURM_JOB_ID.out" || {
    echo "ERROR: QE JOB DONE marker not found" >&2
    exit 12
}
echo "QE_SMOKE_OK"

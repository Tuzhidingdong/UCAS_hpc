#!/usr/bin/env bash
#SBATCH --job-name=orca
#SBATCH --partition=node
#SBATCH --account=YOUR_SLURM_ACCOUNT
#SBATCH --nodes=1
#SBATCH --ntasks=8
#SBATCH --cpus-per-task=1
#SBATCH --mem=24G
#SBATCH --time=04:00:00
#SBATCH --output=slurm-%j.out
#SBATCH --error=slurm-%j.err

# Render @@ORCA_MODULE@@ from hpc-project.json software.preferred_modules.orca.
# ORCA_BIN must be the absolute executable_path returned by UCAS preflight.
set -euo pipefail

source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module load @@ORCA_MODULE@@

ORCA_BIN="@@ORCA_ABSOLUTE_PATH@@"
case "$ORCA_BIN" in
    /*) ;;
    *) echo "ERROR: ORCA_ABSOLUTE_PATH must be an absolute path" >&2; exit 2 ;;
esac
[[ -x "$ORCA_BIN" ]] || { echo "ERROR: absolute ORCA executable is not executable: $ORCA_BIN" >&2; exit 2; }

cd "${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
INPUT="${1:-orca.inp}"
OUTPUT="${2:-orca.out}"
[[ -r "$INPUT" ]] || { echo "ERROR: ORCA input deck is not readable: $INPUT" >&2; exit 2; }

# ORCA uses the OpenMPI stack supplied by its module. Keep one OpenMP thread
# per MPI rank and bind ranks to physical cores through OpenMPI's MCA policy.
export OMP_NUM_THREADS=1
export OMPI_MCA_hwloc_base_binding_policy=core
export OMPI_MCA_rmaps_base_mapping_policy=slot
export OMPI_MCA_hwloc_base_use_hwthreads_as_cpus=false

echo "ORCA executable: $ORCA_BIN"
echo "ORCA module: @@ORCA_MODULE@@"
echo "OpenMPI binding: core / slot"
"$ORCA_BIN" "$INPUT" > "$OUTPUT"
grep -q "ORCA TERMINATED NORMALLY" "$OUTPUT" || {
    echo "ERROR: ORCA normal-termination marker not found" >&2
    exit 12
}

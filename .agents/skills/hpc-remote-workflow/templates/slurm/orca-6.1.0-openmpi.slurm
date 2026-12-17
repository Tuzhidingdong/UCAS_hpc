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

SUBMIT_DIR="${SLURM_SUBMIT_DIR:?SLURM_SUBMIT_DIR is not set}"
JOB_TAG="${SLURM_JOB_ID:-$$}"
cd "$SUBMIT_DIR"
SUBMIT_DIR="$(pwd -P)"

INPUT="${1:-orca.inp}"
OUTPUT="${2:-orca.out}"
if [[ "$INPUT" = /* ]]; then
    INPUT_PATH="$INPUT"
else
    INPUT_PATH="$SUBMIT_DIR/$INPUT"
fi
[[ -r "$INPUT_PATH" ]] || { echo "ERROR: ORCA input deck is not readable: $INPUT" >&2; exit 2; }
INPUT_DIR="$(dirname -- "$INPUT_PATH")"
INPUT_NAME="$(basename -- "$INPUT_PATH")"

# Use node-local scratch only for a single-node job. Multi-node ORCA jobs
# must use the shared submission filesystem so every rank sees the same files.
if [[ "${SLURM_NNODES:-1}" =~ ^[0-9]+$ ]] \
    && [[ "${SLURM_NNODES:-1}" -eq 1 ]] \
    && [[ -n "${SLURM_TMPDIR:-}" && -w "${SLURM_TMPDIR}" ]]; then
    SCRATCH_DIR="${SLURM_TMPDIR}/orca-run-${JOB_TAG}"
else
    SCRATCH_DIR="${SUBMIT_DIR}/.orca_run_${JOB_TAG}"
fi

STAGED_INPUTS=()
ORCA_RC=0

# Always preserve the original application status while returning generated
# artifacts and removing only this job's own scratch directory.
cleanup() {
    local exit_status=$?
    trap - EXIT
    trap '' INT TERM HUP
    set +e

    if [[ -d "$SCRATCH_DIR" ]]; then
        while IFS= read -r -d '' artifact; do
            artifact_name="$(basename -- "$artifact")"
            case "$artifact_name" in
                *.tmp|*SHARKINP*) continue ;;
            esac

            unchanged_input=false
            for staged_input in "${STAGED_INPUTS[@]}"; do
                if [[ "$(basename -- "$staged_input")" == "$artifact_name" ]] \
                    && cmp -s "$artifact" "$staged_input"; then
                    unchanged_input=true
                    break
                fi
            done
            [[ "$unchanged_input" == false ]] || continue

            destination="$SUBMIT_DIR/$artifact_name"
            if [[ -L "$destination" || -d "$destination" ]]; then
                echo "WARNING: refusing unsafe ORCA artifact destination: $destination" >&2
                continue
            fi

            temp_copy="$(mktemp "$SUBMIT_DIR/.orca-copyback-${JOB_TAG}.XXXXXX")" || continue
            if cp -p -- "$artifact" "$temp_copy" && mv -f -- "$temp_copy" "$destination"; then
                :
            else
                rm -f -- "$temp_copy"
                echo "WARNING: could not copy ORCA artifact back: $artifact_name" >&2
            fi
        done < <(find "$SCRATCH_DIR" -mindepth 1 -maxdepth 1 -type f -print0)
    fi

    cd "$SUBMIT_DIR" >/dev/null 2>&1 || true
    rm -rf -- "$SCRATCH_DIR" >/dev/null 2>&1 || true
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

mkdir -p "$SCRATCH_DIR"

if [[ "$OUTPUT" = /* ]]; then
    OUTPUT_PATH="$OUTPUT"
else
    OUTPUT_PATH="$SUBMIT_DIR/$OUTPUT"
fi
mkdir -p "$(dirname -- "$OUTPUT_PATH")"

# Stage only the primary deck and common ORCA sidecars from its own directory.
# nullglob prevents unmatched patterns from being passed to cp.
cp -p -- "$INPUT_PATH" "$SCRATCH_DIR/$INPUT_NAME"
STAGED_INPUTS+=("$INPUT_PATH")
shopt -s nullglob
SIDECAR_FILES=(
    "$INPUT_DIR"/*.xyz
    "$INPUT_DIR"/*.gbw
    "$INPUT_DIR"/*.hess
    "$INPUT_DIR"/*.cmp
    "$INPUT_DIR"/*.bas
    "$INPUT_DIR"/*.pot
    "$INPUT_DIR"/*.pc
)
shopt -u nullglob
for sidecar in "${SIDECAR_FILES[@]}"; do
    [[ -f "$sidecar" ]] || continue
    [[ "$sidecar" == "$INPUT_PATH" ]] && continue
    cp -p -- "$sidecar" "$SCRATCH_DIR/"
    STAGED_INPUTS+=("$sidecar")
done

# ORCA uses the OpenMPI stack supplied by its module. Do not wrap this
# executable in an MPI launcher; keep one OpenMP thread per MPI rank.
export OMP_NUM_THREADS=1
export OMPI_MCA_hwloc_base_binding_policy=core
export OMPI_MCA_rmaps_base_mapping_policy=slot
export OMPI_MCA_hwloc_base_use_hwthreads_as_cpus=false
export TMPDIR="$SCRATCH_DIR"
export ORCA_TMPDIR="$SCRATCH_DIR"

echo "ORCA executable: $ORCA_BIN"
echo "ORCA module: @@ORCA_MODULE@@"
echo "OpenMPI binding: core / slot"
cd "$SCRATCH_DIR"

set +e
"$ORCA_BIN" "$(basename -- "$INPUT_PATH")" > "$OUTPUT_PATH"
ORCA_RC=$?
set -e

if [[ "$ORCA_RC" -ne 0 ]]; then
    echo "ERROR: ORCA exited with status $ORCA_RC" >&2
    exit "$ORCA_RC"
fi
grep -q "ORCA TERMINATED NORMALLY" "$OUTPUT_PATH" || {
    echo "ERROR: ORCA normal-termination marker not found" >&2
    exit 12
}

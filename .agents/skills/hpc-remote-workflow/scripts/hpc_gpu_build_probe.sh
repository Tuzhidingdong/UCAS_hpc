#!/usr/bin/env bash
# Build/device capability probe. Run only inside an allocated GPU job.
# It does not launch an application calculation or prove GPU utilization.
set -u
SOFTWARE="${1:-all}"
case "$SOFTWARE" in all|cp2k|lammps|gromacs) ;; *)
  echo "Usage: $0 [all|cp2k|lammps|gromacs]" >&2; exit 2 ;;
esac

echo "=== Allocation / device visibility ==="
printf 'HOST=%s\n' "$(hostname)"
printf 'SLURM_JOB_ID=%s\n' "${SLURM_JOB_ID:-not-in-slurm}"
printf 'SLURM_JOB_GPUS=%s\n' "${SLURM_JOB_GPUS:-not-reported}"
printf 'CUDA_VISIBLE_DEVICES=%s\n' "${CUDA_VISIBLE_DEVICES:-not-set}"
if command -v nvidia-smi >/dev/null 2>&1; then nvidia-smi -L 2>&1 || true
else echo "nvidia-smi not found"; fi

probe() (
  label="$1"; module_name="$2"; binary="$3"; kind="$4"
  source /etc/profile.d/modules.sh || { echo "MODULES_INIT_FAILED: $module_name"; exit 0; }
  module use /public/env/modules/apps >/dev/null 2>&1 || true
  module use /public/env/modules/tools >/dev/null 2>&1 || true
  if [[ ( "$kind" == "lammps" || "$kind" == "cp2k-oneapi" ) && -d /public/software/oneapi-2025.2/modulefiles ]]; then
    module use /public/software/oneapi-2025.2/modulefiles >/dev/null 2>&1 || true
  fi
  echo
  echo "=== $label ==="
  if ! module load "$module_name" >/dev/null 2>&1; then
    echo "MODULE_LOAD_FAILED: $module_name"; exit 0
  fi
  path="$(command -v "$binary" 2>/dev/null || true)"
  if [[ -z "$path" ]]; then echo "EXECUTABLE_NOT_FOUND: $binary"; exit 0; fi
  echo "module=$module_name"
  echo "executable=$path"
  tmp="$(mktemp)"
  case "$kind" in
    cp2k|cp2k-oneapi)
      "$path" -v >"$tmp" 2>&1 || true
      grep -Ei 'CP2K version|CP2K[ _-]*flags:|compiler:|CUDA|GPU|ACCEL' "$tmp" || true
      flags_line="$(grep -Ei '^ *CP2K[ _-]*flags:' "$tmp" || true)"
      if printf '%s\n' "$flags_line" | grep -Eiq '(^|[^[:alnum:]_])cuda([^[:alnum:]_]|$)'; then
        echo "BUILD_FEATURE_HINT_PRESENT: inspect flags; not proof of device use"
      else echo "NO_GPU_BUILD_FLAG_SEEN"; fi
      ;;
    lammps)
      "$path" -h >"$tmp" 2>&1 || true
      package_lines="$(awk 'tolower($0) ~ /installed packages:/ { print; for (i=0; i<4; i++) if (getline) print }' "$tmp")"
      printf '%s\n' "$package_lines"
      if printf '%s\n' "$package_lines" | grep -Eiq '(^|[[:space:]])(GPU|KOKKOS)([[:space:]]|$)'; then
        echo "BUILD_FEATURE_HINT_PRESENT: verify CUDA backend and L20 compatibility"
      else echo "NO_GPU_OR_KOKKOS_PACKAGE_SEEN"; fi
      ;;
    gromacs)
      "$path" --version >"$tmp" 2>&1 || true
      grep -Ei 'GROMACS version|GPU support|GPU|CUDA|SYCL|OpenCL|MPI library' "$tmp" || true
      if grep -Eiq 'GPU support:[[:space:]]*(CUDA|SYCL|OpenCL)|CUDA support|SYCL support' "$tmp"; then
        echo "BUILD_FEATURE_HINT_PRESENT: verify runtime device detection"
      else echo "NO_GPU_BUILD_SUPPORT_LINE_SEEN"; fi
      ;;
  esac
  rm -f "$tmp"
)

case "$SOFTWARE" in all|cp2k)
  probe "CP2K OpenMPI" cp2k/2025.2-openmpi cp2k.psmp cp2k
  probe "CP2K oneAPI" cp2k/2025.2-oneapi cp2k.psmp cp2k-oneapi
  ;;
esac
case "$SOFTWARE" in all|lammps) probe LAMMPS lammps/22Jul2025 lmp_mpi lammps ;; esac
case "$SOFTWARE" in all|gromacs) probe GROMACS gromacs/2025.4-openmpi gmx_mpi gromacs ;; esac

echo
echo "BUILD_AND_DEVICE_PROBE_COMPLETE"
echo "GPU application use remains UNVERIFIED until a representative run reports GPU use in its own log."

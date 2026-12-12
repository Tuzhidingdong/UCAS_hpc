#!/usr/bin/env bash
# Read-only cluster probe. Safe to run on the login node.
set -u

printf '=== IDENTITY ===\n'
hostname
id
printf 'HOME=%s\n' "${HOME:-unknown}"
printf 'PWD=%s\n' "$PWD"

printf '\n=== SLURM VERSION ===\n'
if command -v srun >/dev/null 2>&1; then
    srun --version
else
    echo "srun not found"
fi

printf '\n=== ACCOUNT ASSOCIATION ===\n'
if command -v sacctmgr >/dev/null 2>&1; then
    sacctmgr -nP show assoc user="$(id -un)" format=User,Account,Partition,QOS 2>&1 || true
fi

printf '\n=== PARTITIONS ===\n'
if command -v sinfo >/dev/null 2>&1; then
    sinfo -o '%P %a %l %D %C' 2>&1
else
    echo "sinfo not found"
fi

printf '\n=== STORAGE ===\n'
df -h "$HOME" 2>&1 || true
findmnt -T "$HOME" 2>&1 || true

printf '\n=== MODULE ENVIRONMENT ===\n'
if [[ -r /etc/profile.d/modules.sh ]]; then
    # shellcheck disable=SC1091
    source /etc/profile.d/modules.sh
    module use /public/env/modules/apps 2>&1 || true
    module use /public/env/modules/tools 2>&1 || true
    module avail 2>&1 | head -n 100
else
    echo "Environment Modules initialization script not found"
fi

printf '\n=== SELECTED EXECUTABLES ===\n'
for cmd in gcc g++ gfortran cmake make mpicc mpirun nvcc nvidia-smi sbatch squeue sacct; do
    if command -v "$cmd" >/dev/null 2>&1; then
        printf '%-12s %s\n' "$cmd" "$(command -v "$cmd")"
    else
        printf '%-12s %s\n' "$cmd" "not in current PATH"
    fi
done

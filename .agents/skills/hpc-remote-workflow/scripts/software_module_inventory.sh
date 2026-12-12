#!/usr/bin/env bash
# Read-only inventory of installed scientific software modules.
# Each module is loaded in an isolated subshell to avoid contaminating another
# application's compiler/MPI environment. This script does not submit jobs.

set -u
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
if [[ -d /public/software/oneapi-2025.2/modulefiles ]]; then
    module use /public/software/oneapi-2025.2/modulefiles
fi

printf 'MODULE\tLOAD\tEXECUTABLES\n'

probe_module() {
    local mod="$1"
    shift
    (
        source /etc/profile.d/modules.sh
        module use /public/env/modules/apps
        module use /public/env/modules/tools
        if [[ -d /public/software/oneapi-2025.2/modulefiles ]]; then
            module use /public/software/oneapi-2025.2/modulefiles
        fi
        if ! module load "$mod" >/dev/null 2>&1; then
            printf '%s\tLOAD_FAILED\t-\n' "$mod"
            exit 0
        fi
        local found=()
        local cmd
        for cmd in "$@"; do
            if command -v "$cmd" >/dev/null 2>&1; then
                found+=("$cmd=$(command -v "$cmd")")
            fi
        done
        if ((${#found[@]} == 0)); then
            printf '%s\tLOADED_NO_KNOWN_BINARY\t-\n' "$mod"
        else
            local IFS=';'
            printf '%s\tLOADED\t%s\n' "$mod" "${found[*]}"
        fi
    )
}

probe_module cp2k/2025.2-openmpi cp2k.psmp
probe_module cp2k/2025.2-oneapi cp2k.psmp
probe_module lammps/22Jul2025 lmp_mpi lmp
probe_module orca/6.1.0 orca
probe_module gromacs/2025.4-openmpi gmx_mpi gmx
probe_module gromacs/2025.4-oneapi gmx
probe_module qe/7.5 pw.x
probe_module gaussian/g16 g16
probe_module amber/24 sander pmemd cpptraj tleap
probe_module amber/26 sander pmemd cpptraj tleap
probe_module namd/3.0.1 namd3 namd2
probe_module vasp/5.4.4 vasp_std vasp_gam vasp_ncl
probe_module vasp/6.4.3-vtst-sol-intel2019 vasp_std vasp_gam vasp_ncl
probe_module vasp/6.4.3-vtst-sol-oneapi2025.2 vasp_std vasp_gam vasp_ncl
probe_module R/4.5.3 Rscript
probe_module wrf/4.5.1 wrf.exe real.exe
probe_module wrf/4.7.1 wrf.exe real.exe

echo "INVENTORY_COMPLETE"

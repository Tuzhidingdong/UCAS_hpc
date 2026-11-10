# UCAS HPC software catalog

Software discovery performed on 2026-11-10. Distinguish between (a) a directory/module file being present, (b) an executable being found after module load, and (c) a real calculation completing successfully. Only CP2K 2025.2 OpenMPI has passed the runtime identity check so far; a production or representative calculation has not yet been submitted through this Skill.

## Module initialization

The default login-shell module path did not expose research modules. The administrator-provided module files are:

```bash
/public/env/modules/apps
/public/env/modules/tools
```

For non-interactive commands and batch scripts:

```bash
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
```

## Discovered application module files

| Module name | Status |
|---|---|
| `cp2k/2025.2-openmpi` | Runtime identity validated |
| `cp2k/2025.2-oneapi` | Module file discovered; runtime not yet validated |
| `lammps/22Jul2025` | Module file discovered; runtime not yet validated |
| `orca/6.1.0` | Module file discovered; runtime not yet validated |
| `gaussian/g16` | Module file discovered; access and runtime not yet validated |
| `gromacs/2025.4-openmpi` | Module file discovered; runtime not yet validated |
| `gromacs/2025.4-oneapi` | Module file discovered; runtime not yet validated |
| `amber/24` | Module file discovered; runtime not yet validated |
| `amber/26` | Module file discovered; runtime not yet validated |
| `namd/3.0.1` | Module file discovered; runtime not yet validated |
| `qe/7.5` | Module file discovered; runtime not yet validated |
| `vasp/5.4.4` | Module file discovered; license/access/runtime not yet validated |
| `vasp/6.4.3-vtst-sol-intel2019` | Module file discovered; license/access/runtime not yet validated |
| `vasp/6.4.3-vtst-sol-oneapi2025.2` | Module file discovered; license/access/runtime not yet validated |
| `R/4.5.3` | Module file discovered; runtime not yet validated |
| `wrf/4.5.1`, `wrf/4.7.1` | Module files discovered; runtime not yet validated |
| `gaussview/6.0.16`, `VESTA/3.5.8`, `VESTA/3.90.5a` | Module files discovered; primarily GUI/visualization tools |

## Discovered tool module files

- `gcc/8.5.0`
- `gcc/13.2.0`
- `intelcompilers/2019`
- `openmpi/4.1.8`
- `openmpi/5.0.9`
- `cmake/3.31.10`
- `anaconda3`
- `conda/2025`
- `conda/python3.12`
- `intelmpi/2019`
- `mkl/2019`

These are module-file discoveries, not proof that every combination is ABI-compatible. Load only the compiler/MPI combination documented by the target application module. Do not stack multiple MPI implementations or compiler runtimes without a demonstrated need.

## Validated CP2K environment

Module:

```bash
module load cp2k/2025.2-openmpi
```

Validated results from a remote SSH command:
- Executable: `/public/software/cp2k-2025.2/exe/local/cp2k.psmp`
- Version: CP2K 2025.2
- Compiler: GCC 14.3.0 (bundled toolchain)
- MPI: OpenMPI 5.0.8 (bundled toolchain)
- PLUMED: `PLUMED_VER=2.9.3`
- The CP2K build flags include `plumed2`, `parallel`, `omp`, `libxc`, `elpa`, `scalapack`, `cosma`, `libtorch`, and other libraries.
- The module reports `CP2K_TOOLCHAIN_OPTIONS=--install-all --with-openmpi --enable-cuda=no --with-deepmd=no`.

Important:
- This specific module is CPU/MPI, with OpenMP support in the executable, but CUDA is disabled in its toolchain options.
- Do not route this executable to the GPU partition on the assumption that it uses L20 GPUs.
- The separate `cp2k/2025.2-oneapi` module must be inspected and tested independently before use.
- The module's PATH and library variables point to a self-contained CP2K toolchain, including GCC 14.3.0 and OpenMPI 5.0.8. Do not load unrelated GCC/OpenMPI modules on top of it.

A minimal non-submitting probe:

```bash
source /etc/profile.d/modules.sh
module use /public/env/modules/apps
module use /public/env/modules/tools
module load cp2k/2025.2-openmpi
command -v cp2k.psmp
cp2k.psmp --version
printf 'PLUMED_VER=%s\n' "$PLUMED_VER"
command -v mpirun
mpirun --version
```

## Other discovered installation directories

The following directories exist under `/public/software`: CP2K 2025.2 (including an oneAPI variant), ORCA 6.1.0, LAMMPS 22Jul2025, GROMACS 2025.4 variants, AMBER 24/26, QE 7.5, VASP variants, Gaussian G16, NAMD 3.0.1, GCC 8.5/13.2, Intel 2019, OpenMPI 4.1.8/5.0.9, oneAPI 2025.2, Anaconda, HDF5, and NetCDF.

A directory existing under `/public/software` does not by itself establish permission, a working executable, or a valid launch command.

## Administrator examples: audit, do not copy blindly

The examples under `/public/example` contain useful evidence about historical launch patterns, but some are stale:
- CP2K examples reference `batch`, `8336c`, `cp2k-2024.3`, or an old unversioned `CP2K` module. These are not the current discovered partition/module names.
- LAMMPS examples reference `batch`, old module `lammps-29Aug2024`, and account `test`.
- The ORCA example references account `reno`; the user's verified Slurm account is `research`.
- One LAMMPS example subdirectory was not readable by the user. Do not attempt to bypass file permissions.

Extract general ideas (SBATCH structure, output naming, working-directory handling) but generate fresh scripts using the current cluster profile and tested application modules.

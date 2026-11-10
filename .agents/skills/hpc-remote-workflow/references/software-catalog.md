# UCAS HPC software catalog

Software discovery performed on 2026-11-10. Distinguish between (a) a module file being present, (b) an executable being found after module load, and (c) a representative calculation completing successfully. CP2K 2025.2 OpenMPI has passed both runtime identity validation and one short H2O-64 Slurm application run. Other module files remain unvalidated until the batch smoke cases below pass.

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


## CP2K H2O-64 short application validation

On 2026-11-10, the project owner reported a successful short Slurm run using the official local input `tests/H2O/H2O-64.inp` (test copy only; original file remained unchanged). The test copy reduced the MD length from 10 to 3 steps. Job `172047` ran on `node07`, partition `node`, account `research`, with 8 MPI tasks, 16 GB memory, and a 15-minute time limit. Slurm reported `COMPLETED`, exit code `0:0`; CP2K output contained the normal `PROGRAM ENDED AT` marker and an energy file was produced. The report states CP2K took approximately 51 seconds.

This validates a short CPU/MPI application run and the upload-submit-monitor-retrieve workflow. It does not validate a full 10-step or production-length trajectory, long-time NVE stability, production performance, GPU execution, or PLUMED-coupled dynamics. PLUMED was built into the executable but was not requested by this input.

Energy-drift reporting must retain the actual comparison window: the reported conserved quantity changed by approximately 0.007419893 Hartree from step 0 to step 3, and by approximately 0.000697332 Hartree from step 1 to step 3. Do not report the complete run as having <0.001 Hartree drift.

A prior failed attempt (`172046`) exited `13:0` because `cp2k.psmp --version | head -n 4` was executed under `set -o pipefail`, causing SIGPIPE when `head` closed the pipe early. Do not pipe executable version output to early-closing consumers under `pipefail`; redirect output to a file or use a reader that consumes the full stream.

Detailed record: [2026-11-10 CP2K H2O-64 validation](../../../../tests/validation/2026-11-10-cp2k-h2o64.md).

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

 
## Batch smoke-test pack

Use [tests/software-smoke/README.md](../../../../tests/software-smoke/README.md) for the one-pass test plan and `manifest.tsv` for per-application status. The module inventory is a read-only preflight, not an application test.

| Application | Minimal case | Initial state | Reason / evidence |
|---|---|---|---|
| CP2K 2025.2/OpenMPI | H2O-64, 3 MD steps | **PASS** | Job 172047, Slurm COMPLETED 0:0, normal CP2K termination marker and energy file |
| LAMMPS 22Jul2025 | Official `examples/melt/in.melt` | READY | One-rank Lennard-Jones melt; no external potential file |
| ORCA 6.1.0 | H2, HF/def2-SVP | READY | Minimal input from ORCA 6.1 manual; single-process |
| GROMACS 2025.4/OpenMPI | Two-Ar LJ system | READY | Self-contained small topology/coordinates/MDP; exercises `grompp` and `mdrun` |
| R 4.5.3 | Base R script | READY | No package dependencies |
| Gaussian G16 | H2, HF/STO-3G | CONDITIONAL | Requires working module, executable and institutional licence access |
| QE 7.5 | Si SCF | CONDITIONAL | Requires `Si.pz-vbc.UPF`; never auto-download or substitute a pseudo |
| AMBER 24/26 | Not staged | BLOCKED | Needs matched `.prmtop` and `.inpcrd` plus force-field provenance |
| NAMD 3.0.1 | Official alanin config pattern | BLOCKED | Official config requires corresponding PSF, PDB and parameter files |
| VASP variants | Not staged | BLOCKED | Requires authorized VASP access and user-provided POTCAR |
| WRF 4.5.1/4.7.1 | Not staged | BLOCKED | Requires a complete model case and meteorological initial/boundary data |
| GaussView / VESTA | GUI | Not a batch test | Interactive visualization tools |

The LAMMPS, ORCA, GROMACS, QE and NAMD sources are linked in the smoke-suite README. A READY label means that a compact input/script pair is staged in GitHub; it does not mean that it has already passed on this cluster. The Agent must update this table only after it has checked the real executable and completed a Slurm run.

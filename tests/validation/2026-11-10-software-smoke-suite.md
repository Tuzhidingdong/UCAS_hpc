# UCAS HPC scientific-software smoke suite

**Run date:** 2026-11-10  
**Cluster:** UCAS HPC  
**Account:** configured locally (login identity omitted from shared evidence)  
**CPU partition:** node  
**Validation type:** minimal application launch and output verification; not a performance benchmark.

## Summary

Seven applications have a reported successful minimal calculation: CP2K, LAMMPS, ORCA, GROMACS, R, Gaussian 16, and Quantum ESPRESSO. Four applications were not submitted because meaningful input/authorization prerequisites were absent: AMBER, NAMD, VASP, and WRF.

All submitted software smoke jobs used the CPU partition node, a single CPU, 1–2 GB requested memory, and short wall-time limits (no more than 10 minutes). CP2K H2O-64 was already validated in Job 172047 and was not rerun.

Detailed machine-readable status: [manifest.tsv](../software-smoke/manifest.tsv).

## Module inventory and environment findings

The module inventory revealed that LAMMPS 22Jul2025 and QE 7.5 depend on Intel oneAPI 2025.2 modulefiles. The module search path required for these installations is:

    /public/software/oneapi-2025.2/modulefiles

The LAMMPS and QE submission scripts, and the module inventory helper, now add this path when it exists. Module initialization remains isolated per software probe so unrelated compiler/MPI stacks are not mixed.

Gaussian 16 was readable by the current user through the research group permissions. Its H2 single-point smoke task completed normally.

The QE installation contained the official Si pseudopotential at:

    /public/software/qe-7.5/EPW/examples/sic/pp/Si.pz-vbc.UPF

SHA-256:

    d75dd6b0be0aa10587fc95900cfd6ba7314d461a8276a81df34f009d0bfc075d

The pseudopotential was staged for the test and hash-checked.

## Application results

| Software | Job ID | Node | Elapsed | Slurm | Application evidence | Result |
|---|---:|---|---:|---|---|---|
| CP2K 2025.2/OpenMPI | 172047 | node07 | ~51 s | COMPLETED, 0:0 | PROGRAM ENDED AT; energy file | PASS |
| LAMMPS 22Jul2025 | 172073 | node07 | 2 s | COMPLETED, 0:0 | Loop time 0.347907 s for 250 steps; LAMMPS_SMOKE_OK | PASS |
| ORCA 6.1.0 | 172080 | node07 | 1 s | COMPLETED, 0:0 | ORCA TERMINATED NORMALLY; ORCA_SMOKE_OK | PASS |
| GROMACS 2025.4/OpenMPI | 172081 | node07 | 1 s | COMPLETED, 0:0 | Finished mdrun; GROMACS_SMOKE_OK | PASS |
| R 4.5.3 | 172076 | node07 | 1 s | COMPLETED, 0:0 | R_SMOKE_OK; R_SMOKE_JOB_OK | PASS |
| Gaussian 16 | 172077 | node07 | 1 s | COMPLETED, 0:0 | Normal termination of Gaussian 16; GAUSSIAN_SMOKE_OK | PASS |
| Quantum ESPRESSO 7.5 | 172078 | node07 | 1 s | COMPLETED, 0:0 | JOB DONE.; QE_SMOKE_OK | PASS |

The returned small outputs and scheduler logs were placed in their local software-case directories, beside the corresponding primary test inputs. The CP2K outputs remain beside tests/H2O/H2O-64.inp.

## Failure corrections

### ORCA input comment syntax

- First attempt: Job 172074 failed immediately while parsing h2.inp.
- The prose lines in the input were not marked as comments. ORCA reported that it expected an input directive at line 3.
- Added the # comment prefix to the two explanatory lines.
- Rechecked and resubmitted only ORCA as Job 172080.
- Result: normal termination and exit code 0:0.

### GROMACS MPI launch option

- First attempt: Job 172075 failed with an MPI_ABORT message stating that thread-MPI rank selection was unavailable in this MPI build.
- The installed gmx_mpi binary is the OpenMPI build and does not accept the thread-MPI-only -ntmpi option.
- Removed -ntmpi 1 and retained -ntomp 1.
- Resubmitted only GROMACS as Job 172081.
- Result: Finished mdrun, GROMACS_SMOKE_OK, exit code 0:0.

## Blocked applications

| Software | Module/executable inspection | Why no calculation was submitted |
|---|---|---|
| AMBER 24/26 | Module loaded; sander found | No matching .prmtop/.inpcrd pair and force-field data |
| NAMD 3.0.1 | Module loaded; namd3 found | No matching PSF/PDB and parameter files |
| VASP variants | Module loaded; vasp_std found | No user-authorized POTCAR was available |
| WRF 4.5.1/4.7.1 | Module loaded; wrf.exe found | No complete case namelist and meteorological initial/boundary data |

These are BLOCKED prerequisites, not application execution failures.

## Validation scope and limitations

- A PASS means the tested binary loaded, the small input launched under Slurm, the scheduler finished with exit code 0:0, and the application-specific normal-termination evidence was present.
- These tests do not establish scientific convergence, parameter validity, production suitability, MPI scaling, or optimal resource requests.
- The one-CPU smoke tests must not be used as production resource profiles.
- GPU use has not been demonstrated by this CPU smoke suite. The known CP2K 2025.2 OpenMPI module is CUDA-disabled. LAMMPS and GROMACS GPU support still require separate build/device/application-use validation on the gpu partition.
- No automatic cleanup of remote working directories or large output files was performed.

## Follow-up

Use the successful cases as baseline launch templates. Run future real calculations with actual project inputs and explicitly selected dependencies, record their Slurm resource usage, and only then build workload-specific resource recommendations. Keep the blocked cases blocked until their required inputs/authorization are available.

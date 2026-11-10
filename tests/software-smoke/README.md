# Software smoke-test suite

This suite is a compact **first-run / installation validation pack**, not a performance benchmark and not a production input deck. Each runnable case uses one CPU, small memory, short wall time, and its own isolated remote job directory.

## Current results

| Software | Minimal case | Status | Evidence / prerequisite |
|---|---|---|---|
| CP2K 2025.2/OpenMPI | H2O-64, 3 MD steps | **PASS** | Job 172047; PROGRAM ENDED AT |
| LAMMPS 22Jul2025 | Official Lennard-Jones melt | **PASS** | Job 172073; LAMMPS_SMOKE_OK |
| ORCA 6.1.0 | H2, HF/def2-SVP | **PASS** | Job 172080; ORCA TERMINATED NORMALLY |
| GROMACS 2025.4/OpenMPI | Two-Ar Lennard-Jones MD | **PASS** | Job 172081; Finished mdrun |
| R 4.5.3 | Base-R calculation and output | **PASS** | Job 172076; R_SMOKE_OK |
| Gaussian G16 | H2, HF/STO-3G | **PASS** | Job 172077; Normal termination of Gaussian 16 |
| Quantum ESPRESSO 7.5 | Si SCF | **PASS** | Job 172078; JOB DONE.; cluster Si pseudo used |
| AMBER 24/26 | Matched topology/coordinate test | **BLOCKED** | Requires .prmtop/.inpcrd and force-field provenance |
| NAMD 3.0.1 | Alanin test | **BLOCKED** | Requires matching PSF, PDB and parameter files |
| VASP variants | VASP smoke test | **BLOCKED** | Requires user-authorized POTCAR |
| WRF 4.5.1/4.7.1 | WRF case test | **BLOCKED** | Requires case namelist and meteorological initial/boundary data |
| GaussView / VESTA | GUI applications | Not batch tested | Validate interactive GUI access separately |

The current measured result for each application is in [the 2026-11-10 validation report](../validation/2026-11-10-software-smoke-suite.md) and `manifest.tsv`. Seven applications passed (CP2K, LAMMPS, ORCA, GROMACS, R, Gaussian 16, QE); AMBER, NAMD, VASP, and WRF are blocked by input or authorization prerequisites. The table above records the prerequisites before the first batch run. A discovered module file is not proof that the executable, licence, pseudopotential, force field, or model data is usable.

## Official example provenance

- LAMMPS and QE modulefiles need the additional oneAPI module path on this cluster: `/public/software/oneapi-2025.2/modulefiles`. The inventory and corresponding Slurm scripts add it only where needed.
- LAMMPS `in.melt` is copied from the official LAMMPS source tree: [examples/melt/in.melt](https://github.com/lammps/lammps/blob/develop/examples/melt/in.melt). The upstream 250-step input is retained unchanged.
- ORCA's H2 input follows the ORCA 6.1 manual's minimal HF/def2-SVP example: [Running ORCA](https://www.faccts.de/docs/orca/6.1/manual/contents/quickstartguide/running.html).
- GROMACS documents the `grompp` → `.tpr` → `mdrun` workflow in its official 2025.4 guide: [Getting started](https://manual.gromacs.org/documentation/2025.4/user-guide/getting-started.html). The tiny two-atom argon fixture here is a repository-authored, self-contained smoke input; it is not represented as an upstream tutorial file.
- QE's Si input is reduced from the official QE `PW/examples/example01` flow: [official example README](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/README) and [official example runner](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/run_example). The official example expects `Si.pz-vbc.UPF`; this repository intentionally does not bundle pseudopotentials or fetch them automatically on the cluster.
- Gaussian's H2 fixture is a minimal conventional G16 single-point input. On this cluster, the current account passed module permission and licence-access checks in Job 172077.
- NAMD's official manual provides an alanin sample configuration, but it explicitly depends on matching coordinates, structure and parameter files: [NAMD 3.0 sample configurations](https://www.ks.uiuc.edu/Research/namd/3.0/ug/node91.html).

## Agent batch workflow

When the user asks to run this suite, execute all eligible cases in one pass rather than asking for one software at a time:

1. Read this README, `manifest.tsv`, the current software catalog, and the cluster profile.
2. Read the current status in manifest.tsv and the latest validation report. A PASS is terminal for routine checks: do not repeat it. A BLOCKED case remains unsubmitted until its required files or authorization are supplied. Run the installed helper scripts/software_module_inventory.sh through SSH only when module files or environment paths may have changed; this is read-only.
3. Submit jobs only for cases that are genuinely NOT_RUN/READY and whose module, executable and required inputs pass preflight. On the first suite run this included LAMMPS, ORCA, GROMACS and R; Gaussian and QE were submitted only after the site licence and cluster Si pseudopotential prerequisites were checked. For later regression, run only the affected case.7. Follow every Job ID through `sacct` and inspect the application-level success marker. A zero Slurm exit code alone is not enough.
8. Retrieve only small logs and expected summaries. Per the Skill, place them directly beside the primary local input file for that case; do not create a separate local results directory. Preserve existing files and use the Job-ID suffix rule on conflicts.
9. Write a concise validation record listing each case as PASS, FAIL, or BLOCKED, with module, executable path, Job ID (if submitted), node, elapsed time, exit code, application success evidence, output paths and any corrective action.

### Failure policy

- If a case passes its scheduler and application checks, record it as passed and leave its inputs/script unchanged in later runs.
- If it fails, classify the problem (module load, executable, launch/MPI, input, dependency, resource, or application error), fix only that case, and rerun only that case.
- Do not silently change the official source example's physical model. Smoke-only reductions must be explicit and traceable.
- Never download pseudopotentials, POTCAR, licensed force fields, or large tutorial datasets without checking provenance, licence/access, size, and the user's authorization.
- Never remove scratch, restart, trajectory, or output files as automatic cleanup.

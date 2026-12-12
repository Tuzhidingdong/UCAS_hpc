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

The current measured result for each application is in [the 2026-11-10 validation report](../validation/2026-11-10-software-smoke-suite.md) and `manifest.tsv`. Seven applications passed (CP2K, LAMMPS, ORCA, GROMACS, R, Gaussian 16, QE); AMBER, NAMD, VASP, and WRF are blocked by input or authorization prerequisites. The table above records the final test outcomes and evidence. A discovered module file is not proof that the executable, licence, pseudopotential, force field, or model data is usable.

## Official example provenance

- LAMMPS and QE modulefiles need the additional oneAPI module path on this cluster: `/public/software/oneapi-2025.2/modulefiles`. The inventory and corresponding Slurm scripts add it only where needed.
- LAMMPS `in.melt` is copied from the official LAMMPS source tree: [examples/melt/in.melt](https://github.com/lammps/lammps/blob/develop/examples/melt/in.melt). The upstream 250-step input is retained unchanged.
- ORCA's H2 input follows the ORCA 6.1 manual's minimal HF/def2-SVP example: [Running ORCA](https://www.faccts.de/docs/orca/6.1/manual/contents/quickstartguide/running.html).
- GROMACS documents the `grompp` → `.tpr` → `mdrun` workflow in its official 2025.4 guide: [Getting started](https://manual.gromacs.org/documentation/2025.4/user-guide/getting-started.html). The tiny two-atom argon fixture here is a repository-authored, self-contained smoke input; it is not represented as an upstream tutorial file.
- QE's Si input is reduced from the official QE `PW/examples/example01` flow: [official example README](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/README) and [official example runner](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/run_example). The official example expects `Si.pz-vbc.UPF`; this repository intentionally does not bundle pseudopotentials or fetch them automatically on the cluster.
- Gaussian's H2 fixture is a minimal conventional G16 single-point input. On this cluster, the current account passed module permission and licence-access checks in Job 172077.
- NAMD's official manual provides an alanin sample configuration, but it explicitly depends on matching coordinates, structure and parameter files: [NAMD 3.0 sample configurations](https://www.ks.uiuc.edu/Research/namd/3.0/ug/node91.html).

## Agent batch workflow

When the user asks to run or revalidate this suite, batch eligible tests in one pass rather than asking about each application separately.

1. Read this README, manifest.tsv, the software catalog, and the cluster profile.
2. Treat manifest.tsv final_status as the current source of truth. PASS is terminal for routine use; do not repeat a passing case. BLOCKED remains unsubmitted until its missing input or authorization is available.
3. Run the read-only software_module_inventory.sh only when modules or environment paths may have changed. It loads each module in an isolated shell and does not submit jobs.
4. Submit only cases marked NOT_RUN or READY whose module, executable, required inputs, and license checks pass. The 2026-11-10 first batch already passed LAMMPS, ORCA, GROMACS, R, Gaussian and QE; those are not routine reruns. Regress only a case affected by a relevant software/input/script change or explicit user request.
5. Keep each test in a unique remote directory, use the Slurm account configured for the current user and a currently valid CPU partition, and keep resource requests small. Never run calculations on the login node.
6. Stage only the required files. Normalize staged Slurm scripts to UTF-8/LF, verify SHA-256 on both ends, and never overwrite an existing remote directory.
7. Submit independent eligible jobs so a single application failure does not block others. Record each returned Job ID.
8. Synchronize scheduler facts, inspect the application-specific normal-termination marker, and verify expected outputs. Slurm COMPLETED alone is not an application PASS.
9. Retrieve only small logs/summaries beside the corresponding primary local input. Preserve local files and apply the Job-ID suffix conflict policy. Update the manifest and validation record with PASS, FAIL, or BLOCKED plus evidence.

A passing case is left alone. A failed case is diagnosed and corrected in isolation; unrelated successful scripts are not rewritten. These smoke tests do not establish scientific convergence, production suitability, MPI scaling, GPU support, or optimal production resources.

### Failure policy

- If a case passes its scheduler and application checks, record it as passed and leave its inputs/script unchanged in later runs.
- If it fails, classify the problem (module load, executable, launch/MPI, input, dependency, resource, or application error), fix only that case, and rerun only that case.
- Do not silently change the official source example's physical model. Smoke-only reductions must be explicit and traceable.
- Never download pseudopotentials, POTCAR, licensed force fields, or large tutorial datasets without checking provenance, licence/access, size, and the user's authorization.
- Never remove scratch, restart, trajectory, or output files as automatic cleanup.

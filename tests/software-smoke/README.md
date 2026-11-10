# Software smoke-test suite

This suite is a compact **first-run / installation validation pack**, not a performance benchmark and not a production input deck. Each runnable case uses one CPU, small memory, short wall time, and its own isolated remote job directory.

## Cases

| Software | Test | State before first suite run | External requirement |
|---|---|---|---|
| CP2K 2025.2/OpenMPI | H2O-64, 3 MD steps | **Already passed** as Job 172047 on 2026-11-10; do not repeat automatically | None for that recorded test |
| LAMMPS 22Jul2025 | Official Lennard-Jones melt example | Ready | None |
| ORCA 6.1.0 | Official-manual H2 / HF / def2-SVP single point | Ready | ORCA module access |
| GROMACS 2025.4/OpenMPI | Tiny two-Ar Lennard-Jones MD workflow | Ready | None; self-contained fixture |
| R 4.5.3 | Base-R arithmetic / file-output job | Ready | None |
| Gaussian G16 | H2 / HF / STO-3G single point | Conditional | Module and site licence access |
| Quantum ESPRESSO 7.5 | Short Si SCF adapted from the official example01 | Conditional | The official `Si.pz-vbc.UPF` file must already be available or be provided with valid provenance |
| AMBER 24/26 | No fixture committed | Fixture-dependent | Requires a matched `.prmtop` / `.inpcrd` pair and force-field provenance |
| NAMD 3.0.1 | Official alanin config pattern documented | Fixture-dependent | Requires matching PSF, PDB and parameter files |
| VASP | No run submitted by default | Blocked until explicitly prepared | Valid account/licence access and user-authorized POTCAR |
| WRF | No run submitted by default | Input-data dependent | A valid case directory with namelist and meteorological initial/boundary data |
| GaussView / VESTA | GUI applications | Not a Slurm calculation test | Validate GUI access separately |

The current measured result for each application is in [the 2026-11-10 validation report](../validation/2026-11-10-software-smoke-suite.md) and `manifest.tsv`. Seven applications passed (CP2K, LAMMPS, ORCA, GROMACS, R, Gaussian 16, QE); AMBER, NAMD, VASP, and WRF are blocked by input or authorization prerequisites. The table above records the prerequisites before the first batch run. A discovered module file is not proof that the executable, licence, pseudopotential, force field, or model data is usable.

## Official example provenance

- LAMMPS and QE modulefiles need the additional oneAPI module path on this cluster: `/public/software/oneapi-2025.2/modulefiles`. The inventory and corresponding Slurm scripts add it only where needed.
- LAMMPS `in.melt` is copied from the official LAMMPS source tree: [examples/melt/in.melt](https://github.com/lammps/lammps/blob/develop/examples/melt/in.melt). The upstream 250-step input is retained unchanged.
- ORCA's H2 input follows the ORCA 6.1 manual's minimal HF/def2-SVP example: [Running ORCA](https://www.faccts.de/docs/orca/6.1/manual/contents/quickstartguide/running.html).
- GROMACS documents the `grompp` → `.tpr` → `mdrun` workflow in its official 2025.4 guide: [Getting started](https://manual.gromacs.org/documentation/2025.4/user-guide/getting-started.html). The tiny two-atom argon fixture here is a repository-authored, self-contained smoke input; it is not represented as an upstream tutorial file.
- QE's Si input is reduced from the official QE `PW/examples/example01` flow: [official example README](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/README) and [official example runner](https://github.com/QEF/q-e/blob/develop/PW/examples/example01/run_example). The official example expects `Si.pz-vbc.UPF`; this repository intentionally does not bundle pseudopotentials or fetch them automatically on the cluster.
- Gaussian's H2 fixture is a minimal conventional G16 single-point input. Gaussian execution is conditional on the site's module and licence.
- NAMD's official manual provides an alanin sample configuration, but it explicitly depends on matching coordinates, structure and parameter files: [NAMD 3.0 sample configurations](https://www.ks.uiuc.edu/Research/namd/3.0/ug/node91.html).

## Agent batch workflow

When the user asks to run this suite, execute all eligible cases in one pass rather than asking for one software at a time:

1. Read this README, `manifest.tsv`, the current software catalog, and the cluster profile.
2. Run the installed helper `scripts/software_module_inventory.sh` through SSH (or the source copy at the repository's top-level `scripts/software_module_inventory.sh`). This is read-only and probes each module in a clean subshell; it does not submit jobs.
3. Do not rerun the CP2K application test already recorded as passed unless the user asks for regression testing or the CP2K module/input has changed.
4. Submit independent jobs for every `READY` case whose module and executable pass preflight: LAMMPS, ORCA, GROMACS, and R. Submit Gaussian only if its module loads and the executable is exposed. Submit QE only after a readable `Si.pz-vbc.UPF` has been found and its origin is recorded. Do not spend a job slot on a case whose required files are absent.
5. Keep each software case isolated in a unique remote directory, use the tested `research` account and live-valid partition, and use the resource requests in the corresponding Slurm script. Do not run calculations on the login node.
6. Normalize the staged Slurm script to UTF-8/LF, verify uploaded SHA-256 values, then submit. One failed case must not prevent the other cases from running.
7. Follow every Job ID through `sacct` and inspect the application-level success marker. A zero Slurm exit code alone is not enough.
8. Retrieve only small logs and expected summaries. Per the Skill, place them directly beside the primary local input file for that case; do not create a separate local results directory. Preserve existing files and use the Job-ID suffix rule on conflicts.
9. Write a concise validation record listing each case as PASS, FAIL, or BLOCKED, with module, executable path, Job ID (if submitted), node, elapsed time, exit code, application success evidence, output paths and any corrective action.

### Failure policy

- If a case passes its scheduler and application checks, record it as passed and leave its inputs/script unchanged in later runs.
- If it fails, classify the problem (module load, executable, launch/MPI, input, dependency, resource, or application error), fix only that case, and rerun only that case.
- Do not silently change the official source example's physical model. Smoke-only reductions must be explicit and traceable.
- Never download pseudopotentials, POTCAR, licensed force fields, or large tutorial datasets without checking provenance, licence/access, size, and the user's authorization.
- Never remove scratch, restart, trajectory, or output files as automatic cleanup.

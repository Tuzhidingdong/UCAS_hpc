# UCAS HPC Remote Workflow

A project-local Agent Skill for using the UCAS HPC cluster from a Windows workstation while keeping modeling, scripting, visualization, and post-processing in the local workspace.

The remote cluster is treated as a **compute execution target**, not as a remote desktop or mounted drive.

## Repository layout

```text
.agents/skills/hpc-remote-workflow/
  SKILL.md
  references/
    ucas-hpc-profile.md
    software-catalog.md
    slurm-and-storage.md
  scripts/
    hpc_probe.sh
    job_status.sh
    log_tail.sh
    checksum_manifest.py
    normalize_slurm.ps1
tests/
  smoke/
    README.md
    hello-world.slurm
    payload.txt
.gitattributes
  templates/
    project-config/hpc-project.example.json
    slurm/cp2k-2025.2-openmpi.slurm
install.ps1
```

## Install into a local project

Clone this repository, then run in PowerShell:

```powershell
git clone https://github.com/Tuzhidingdong/UCAS_hpc.git
cd UCAS_hpc
.\install.ps1 -WorkspacePath "E:\path\to\your\local-project"
```

The installer copies the Skill into:

```text
<workspace>/.agents/skills/hpc-remote-workflow/
```

It does not modify SSH configuration, upload files, install software, or submit jobs.

## Connection

The workstation should have an OpenSSH config alias named `hpc` that reaches the login node through the `master` jump host. The alias has already been validated interactively by the project owner. See the Skill profile for the currently verified endpoint and account settings.

Never put a private key, password, token, or other credential in this repository.

## Scope of the first release

- Read-only environment discovery and status checks.
- Explicit local-to-remote project mapping.
- Selective file transfer with SHA-256 verification.
- Slurm script preparation, submission, monitoring, and accounting.
- Bounded log inspection and selective result retrieval.
- Reuse of administrator-provided software modules, with user-managed installations as a fallback.

The first validated software environment is CP2K 2025.2 with the administrator-provided OpenMPI build. No real production job is submitted by installation or probing.

## Safety defaults

- Never run substantial calculations on the login node.
- Never download an entire trajectory or calculation directory by default.
- Never delete or overwrite remote data without explicit authorization.
- Never cancel a job without explicit authorization.
- A user request to submit a named calculation authorizes submission only when the input, destination, partition, resource request, and job script are sufficiently determined; otherwise prepare a preview and ask only for the missing decision.
- Do not infer GPU support from the presence of a GPU partition. Verify the executable build and runtime separately.

## End-to-end smoke test

After installation, follow [tests/smoke/README.md](tests/smoke/README.md). It transfers two tiny files, checks their SHA-256 digests, submits a one-CPU/five-second Slurm job, verifies the Job ID and accounting state, inspects the log, and retrieves that small log. It does not run CP2K or touch existing calculation data.

The smoke-test directory is retained on the remote side for inspection; no automatic cleanup is performed.

The repository includes `.gitattributes` rules for LF line endings and a PowerShell helper to normalize staged Slurm scripts before upload. This prevents common Windows CRLF/`sbatch` incompatibilities.

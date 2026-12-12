# Quantum ESPRESSO smoke case

The Si SCF deck is reduced from the official QE `PW/examples/example01` input flow. It expects the standard file `Si.pz-vbc.UPF` in this directory.

The official example runner documents this file in its `PSEUDO_LIST`, and may download it into a shared pseudo directory. This repository does **not** perform that automatic download: it is unsafe to assume network access, writable shared storage, or the provenance of an arbitrary pseudo file on the cluster.

Before submitting:
1. Load `qe/7.5` and locate `pw.x`.
2. Check for a readable `Si.pz-vbc.UPF` in an administrator-provided QE pseudo directory or another user-authorized source.
3. If available, stage a copy beside `si.scf.in` and record its origin and SHA-256.
4. Only then submit `job.slurm`.

If the pseudo file is not available, mark QE as `BLOCKED_PSEUDOPOTENTIAL`. Do not substitute a different pseudo without updating the input and recording the source. Do not submit a job merely to obtain the expected blocked status.

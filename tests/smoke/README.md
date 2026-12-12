# End-to-end smoke test

This test exercises the local-to-HPC control path without launching a scientific application:

1. Create an isolated local test folder.
2. Create a unique remote test folder under the user's GPFS Home.
3. Upload two tiny text files using SCP.
4. Compare local and remote SHA-256 checksums.
5. Submit a one-CPU, one-node, five-second Slurm job.
6. Track its Job ID with `squeue` and `sacct`.
7. Read the bounded Slurm output and retrieve that small log.
8. Verify the downloaded log exists locally.

It consumes at most one CPU for approximately five seconds after it starts. It does not load CP2K, use GPUs, compile software, or touch existing project data. The remote test directory is intentionally left in place for inspection; nothing is deleted. The repository's `.gitattributes` forces LF checkout for Slurm scripts, and the test explicitly normalizes its staged copy as an additional safeguard.

## Prerequisites

- The local SSH alias `hpc` works without password prompts.
- OpenSSH `ssh` and `scp` are available in PowerShell.
- The repository has been cloned.
- Run commands below from the repository root, e.g. `F:\cp2k practical\UCAS_hpc`.

## 1. Prepare local test files

In PowerShell:

```powershell
$LocalTest = "F:\cp2k practical\.hpc-smoke-test"
New-Item -ItemType Directory -Path $LocalTest -Force | Out-Null
Copy-Item ".\tests\smoke\payload.txt" $LocalTest
Copy-Item ".\tests\smoke\hello-world.slurm" $LocalTest

# Normalize the staged copy only; the repository source remains untouched.
& ".\.agents\skills\hpc-remote-workflow\scripts\normalize_slurm.ps1" -Path (Join-Path $LocalTest "hello-world.slurm")
```

## 2. Create a unique remote test directory

```powershell
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$RemoteTest = "/hpcdata/home/<slurm-account>/<login-user>/projects/hpc-smoke-$Stamp"
ssh hpc "mkdir -p '$RemoteTest'"
if ($LASTEXITCODE -ne 0) { throw "Could not create remote test directory" }
```

This creates only the named test directory under the user's Home. It does not modify any existing project directory.

## 3. Upload the two explicit files

```powershell
scp "$LocalTest\payload.txt" "$LocalTest\hello-world.slurm" "hpc:$RemoteTest/"
if ($LASTEXITCODE -ne 0) { throw "SCP upload failed" }
```

## 4. Verify SHA-256 before submission

Local:

```powershell
Get-FileHash "$LocalTest\payload.txt" -Algorithm SHA256
Get-FileHash "$LocalTest\hello-world.slurm" -Algorithm SHA256
```

Remote:

```powershell
ssh hpc "cd '$RemoteTest' && sha256sum payload.txt hello-world.slurm"
```

Compare each local SHA-256 value with the corresponding remote value. Do not submit if they differ.

## 5. Submit the tiny Slurm job

```powershell
$SubmitOutput = ssh hpc "cd '$RemoteTest' && sbatch hello-world.slurm"
$SubmitOutput
if ($LASTEXITCODE -ne 0) { throw "sbatch command failed" }

$SubmitText = $SubmitOutput -join "`n"
$Match = [regex]::Match($SubmitText, "Submitted batch job (\d+)")
if (-not $Match.Success) { throw "Could not parse Job ID from sbatch output" }
$JobId = $Match.Groups[1].Value
"Job ID = $JobId"
```

The script requests one CPU, 1 GB memory, and a five-minute wall-time limit. It sleeps for only five seconds once scheduled. Queue wait time may be longer.

## 6. Monitor the Job ID

```powershell
ssh hpc "squeue -j $JobId"
ssh hpc "sacct -X -j $JobId --format=JobID,JobName,Partition,State,Elapsed,AllocCPUS,MaxRSS,ExitCode"
```

If the job has just completed and the accounting record is not yet visible, run the `sacct` command again after a short interval. A blank `squeue` result alone does not prove success.

Expected terminal state: `COMPLETED`, with exit code `0:0`.

## 7. Inspect and retrieve the small log

```powershell
ssh hpc "tail -n 40 '$RemoteTest/slurm-$JobId.out'"
$LocalLog = Join-Path $LocalTest "slurm-$JobId.out"
scp "hpc:$RemoteTest/slurm-$JobId.out" $LocalLog
Get-Content $LocalLog
```

Expected log includes:
- Hostname of the allocated compute node.
- Linux user.
- Job ID and Slurm job directory.
- Successful read of `payload.txt`.
- A final `SMOKE_TEST_OK` marker.

## Acceptance criteria

The transport + scheduler workflow passes when:
- Both uploaded files have matching SHA-256 digests.
- `sbatch` returns a Job ID.
- `sacct` reports `COMPLETED` and `0:0`.
- The remote Slurm log contains `SMOKE_TEST_OK`.
- The retrieved local log is readable.

This test does **not** yet validate CP2K numerical execution. CP2K runtime validation is a separate, next-stage test using a small isolated input and the `cp2k/2025.2-openmpi` module.

## Cleanup

The test directory is retained on purpose so the owner can inspect it. Do not remove it automatically. After validating the workflow, the user may explicitly request removal of this exact smoke-test directory.

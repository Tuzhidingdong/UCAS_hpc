[CmdletBinding()]
param(
    [Parameter()]
    [string]$WorkspacePath = (Get-Location).Path,

    [Parameter()]
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$source = Join-Path $PSScriptRoot ".agents\skills\hpc-remote-workflow"
$destination = Join-Path $WorkspacePath ".agents\skills\hpc-remote-workflow"

if (-not (Test-Path -LiteralPath $source -PathType Container)) {
    throw "Skill source directory was not found: $source"
}

if (-not (Test-Path -LiteralPath $WorkspacePath -PathType Container)) {
    throw "Workspace directory does not exist: $WorkspacePath"
}

if ((Test-Path -LiteralPath $destination) -and -not $Force) {
    throw "Skill already exists at '$destination'. Re-run with -Force to update its files."
}

$parent = Split-Path -Parent $destination
New-Item -ItemType Directory -Path $parent -Force | Out-Null
New-Item -ItemType Directory -Path $destination -Force | Out-Null

Copy-Item -Path (Join-Path $source "*") -Destination $destination -Recurse -Force

# Bundle the batch smoke suite inside the installed Skill so the Agent can
# find the test inputs after installation, without depending on the clone path.
$smokeSource = Join-Path $PSScriptRoot "tests\software-smoke"
$smokeDestination = Join-Path $destination "tests\software-smoke"
if (-not (Test-Path -LiteralPath $smokeSource -PathType Container)) {
    throw "Software smoke-test source directory was not found: $smokeSource"
}
New-Item -ItemType Directory -Path $smokeDestination -Force | Out-Null
Copy-Item -Path (Join-Path $smokeSource "*") -Destination $smokeDestination -Recurse -Force

# Keep the read-only module inventory helper with the installed Skill scripts.
$inventorySource = Join-Path $PSScriptRoot "scripts\software_module_inventory.sh"
$inventoryDestination = Join-Path $destination "scripts\software_module_inventory.sh"
if (-not (Test-Path -LiteralPath $inventorySource -PathType Leaf)) {
    throw "Software inventory helper was not found: $inventorySource"
}
Copy-Item -LiteralPath $inventorySource -Destination $inventoryDestination -Force


# Verify that the installed callable runtime includes the existing ledger and UCAS template.
$requiredCallableFiles = @(
    (Join-Path $destination "scripts\ucas_hpc_cli.py"),
    (Join-Path $destination "scripts\hpc_job_record.py"),
    (Join-Path $destination "templates\slurm\cp2k-2025.2-openmpi.slurm"),
    (Join-Path $destination "templates\project-config\hpc-project.example.json")
)
foreach ($requiredFile in $requiredCallableFiles) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "The installed callable runtime is incomplete: $requiredFile"
    }
}

# Copy a sanitized local configuration starter without overwriting existing user data.
$workspaceExample = Join-Path $WorkspacePath "hpc-project.example.json"
if (-not (Test-Path -LiteralPath $workspaceExample -PathType Leaf)) {
    Copy-Item -LiteralPath (Join-Path $destination "templates\project-config\hpc-project.example.json") -Destination $workspaceExample
}

Write-Host "Installed hpc-remote-workflow to:"
Write-Host "  $destination"
Write-Host "Bundled software smoke suite:"
Write-Host "  $smokeDestination"
Write-Host ""
Write-Host "The installer only copied local Skill and test files. It did not modify SSH, contact the HPC, upload data, or submit jobs."


# Copy the versioned callable-interface contract beside the installed Skill.
$contractSource = Join-Path $PSScriptRoot "docs"
$contractDestination = Join-Path $destination "references\contracts"
$contractFiles = @(
    "UCAS_HPC_CALLABLE_INTERFACE_V1.md",
    "ucas-hpc-request.schema.json",
    "ucas-hpc-response.schema.json"
)
New-Item -ItemType Directory -Path $contractDestination -Force | Out-Null
foreach ($contractFile in $contractFiles) {
    $sourceFile = Join-Path $contractSource $contractFile
    if (-not (Test-Path -LiteralPath $sourceFile -PathType Leaf)) {
        throw "Callable-interface contract file was not found: $sourceFile"
    }
    Copy-Item -LiteralPath $sourceFile -Destination (Join-Path $contractDestination $contractFile) -Force
}

Write-Host "Local resource-profile example:"
Write-Host "  $workspaceExample"
Write-Host "Create hpc-project.json from this example and review its resource profile before use."
Write-Host ""
Write-Host "Callable-interface contract:"
Write-Host "  $contractDestination"

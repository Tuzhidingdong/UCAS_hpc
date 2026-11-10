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

Write-Host "Installed hpc-remote-workflow to:"
Write-Host "  $destination"
Write-Host ""
Write-Host "The installer only copied local Skill files. It did not modify SSH, contact the HPC, upload data, or submit jobs."

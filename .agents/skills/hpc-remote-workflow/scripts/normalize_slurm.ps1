[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Path
)

$ErrorActionPreference = "Stop"

$resolved = (Resolve-Path -LiteralPath $Path).Path
$item = Get-Item -LiteralPath $resolved

if ($item.PSIsContainer) {
    throw "Path must point to one text file, not a directory."
}

$bytes = [System.IO.File]::ReadAllBytes($resolved)
if ($bytes -contains 0) {
    throw "The file contains NUL bytes and does not look like a plain text Slurm script."
}

$utf8Strict = [System.Text.UTF8Encoding]::new($false, $true)
try {
    $content = $utf8Strict.GetString($bytes)
}
catch {
    throw "The file is not valid UTF-8 text. Refusing to rewrite it."
}

$crlfCount = ([regex]::Matches($content, "`r`n")).Count
$bareCrCount = ([regex]::Matches($content, "`r(?!`n)")).Count
$lfCount = ([regex]::Matches($content, "(?<!`r)`n")).Count

$normalized = $content -replace "`r`n?", "`n"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText($resolved, $normalized, $utf8NoBom)

Write-Host "Normalized Slurm script to UTF-8 without BOM and LF line endings:"
Write-Host "  $resolved"
Write-Host "Before: CRLF=$crlfCount, bare-CR=$bareCrCount, LF=$lfCount"
Write-Host "After:  LF-only"

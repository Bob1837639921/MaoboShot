param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $current = git rev-parse HEAD
    if ($LASTEXITCODE) { throw 'Cannot read HEAD.' }
    $remote = git ls-remote --exit-code origin refs/heads/main
    if ($LASTEXITCODE) { throw 'Cannot read remote main.' }
    Write-Output "Local HEAD: $current"
    Write-Output "Remote: $remote"
    if ($CheckOnly) { return }
    $branch = git branch --show-current
    if ($branch -ne 'main') { throw 'Switch to main before updating.' }
    $dirty = git status --porcelain
    if ($LASTEXITCODE -or $dirty) { throw 'Save and commit local changes before updating.' }
    git pull --ff-only origin main
    if ($LASTEXITCODE) { throw 'Fast-forward failed.' }
    & .\.venv\Scripts\python.exe -m unittest discover -s tests
    if ($LASTEXITCODE) { throw 'Tests failed. Installed copy was not replaced.' }
    & .\rebuild-local.ps1
} finally {
    Pop-Location
}

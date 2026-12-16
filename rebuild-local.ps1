$ErrorActionPreference = 'Stop'

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$programsDir = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs'
New-Item -ItemType Directory -Path $programsDir -Force | Out-Null
$programsDir = (Resolve-Path -LiteralPath $programsDir).ProviderPath
$installDir = Join-Path $programsDir 'ManboShot'
$installedExe = Join-Path $installDir 'ManboShot.exe'
$desktopDir = [Environment]::GetFolderPath('DesktopDirectory')
$shortcutPath = Join-Path $desktopDir 'ManboShot.lnk'
$stageDir = Join-Path $programsDir ('.ManboShot-build-' + [Guid]::NewGuid().ToString('N'))
$previousDir = Join-Path $stageDir 'previous'
$mutex = [Threading.Mutex]::new($false, 'Local\ManboShot.RebuildLocal')
$ownsMutex = $false
$keepStage = $false

try {
    try {
        $ownsMutex = $mutex.WaitOne(0)
    } catch [Threading.AbandonedMutexException] {
        $ownsMutex = $true
    }
    if (-not $ownsMutex) { throw 'A local ManboShot rebuild is already running.' }

    & $python (Join-Path $PSScriptRoot 'build_exe.py') --output-root $stageDir
    if ($LASTEXITCODE -ne 0) { throw "Packaging failed (exit code $LASTEXITCODE)." }

    $bundle = Join-Path $stageDir 'dist\ManboShot'
    if (-not (Test-Path -LiteralPath (Join-Path $bundle 'ManboShot.exe') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $bundle '_internal\icon.ico') -PathType Leaf)) {
        throw 'The new package is missing the executable or bundled icon.'
    }

    $running = Get-Process -Name ManboShot -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $installedExe }
    foreach ($process in $running) {
        if (-not $process.CloseMainWindow() -or -not $process.WaitForExit(2000)) {
            if (-not $process.HasExited) { Stop-Process -InputObject $process -ErrorAction Stop }
            if (-not $process.WaitForExit(5000)) { throw 'The installed application is still running.' }
        }
    }

    if (Test-Path -LiteralPath $installDir) {
        $previousInstall = Get-Item -LiteralPath $installDir
        if (-not (Test-Path -LiteralPath $installedExe -PathType Leaf) -or
            ($previousInstall.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Refusing to replace an unrecognized installation directory: $installDir"
        }
        Move-Item -LiteralPath $installDir -Destination $previousDir
    }
    try {
        Move-Item -LiteralPath $bundle -Destination $installDir
    } catch {
        if (Test-Path -LiteralPath $previousDir) {
            $keepStage = $true
            Move-Item -LiteralPath $previousDir -Destination $installDir
            $keepStage = $false
        }
        throw
    }

    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $installedIcon = Join-Path $installDir '_internal\icon.ico'
    $iconLocation = "$installedIcon,0"
    if ($shortcut.TargetPath -ne $installedExe -or $shortcut.WorkingDirectory -ne $installDir -or
        $shortcut.Arguments -ne '--no-admin' -or $shortcut.IconLocation -ne $iconLocation) {
        $shortcut.TargetPath = $installedExe
        $shortcut.WorkingDirectory = $installDir
        $shortcut.Arguments = '--no-admin'
        $shortcut.IconLocation = $iconLocation
        $shortcut.Description = 'ManboShot'
        $shortcut.Save()
    }
    Start-Process -FilePath $shortcutPath
    Write-Output "Installed: $installedExe"
    Write-Output "Desktop shortcut: $shortcutPath"
} finally {
    try {
        if (-not $keepStage -and (Test-Path -LiteralPath $stageDir -PathType Container)) {
            $stage = Get-Item -LiteralPath $stageDir
            if ($stage.Parent.FullName -eq $programsDir -and $stage.Name -match '^\.ManboShot-build-[a-f0-9]{32}$' -and
                -not ($stage.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                Remove-Item -LiteralPath $stage.FullName -Recurse -Force
            }
        }
    } finally {
        if ($ownsMutex) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

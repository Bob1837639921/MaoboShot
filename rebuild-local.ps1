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

    $bundle = Join-Path $stageDir 'dist\ManboShot'
    & $python (Join-Path $PSScriptRoot 'build_exe.py') --output-root $stageDir
    if ($LASTEXITCODE -ne 0) { throw "Packaging failed (exit code $LASTEXITCODE)." }
    if (-not (Test-Path -LiteralPath (Join-Path $bundle 'ManboShot.exe') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $bundle '_internal\icon.ico') -PathType Leaf)) {
        throw 'The new package is missing the executable or bundled icon.'
    }

    # Let Inno Setup own file tracking for managed installations.
    $managed = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.Desktop_is1' -ErrorAction SilentlyContinue
    if ($managed) {
        $installDir = $managed.InstallLocation.TrimEnd('\')
        $installedExe = Join-Path $installDir 'ManboShot.exe'
        & $python (Join-Path $PSScriptRoot 'package_installer.py') --bundle $bundle
        if ($LASTEXITCODE -ne 0) { throw 'Installer build failed.' }
        $version = (Get-Item -LiteralPath (Join-Path $bundle 'ManboShot.exe')).VersionInfo.ProductVersion
        $installer = Join-Path $PSScriptRoot "release\ManboShot-Setup-$version.exe"
        if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw 'Missing setup.' }
    } elseif (Test-Path -LiteralPath (Join-Path $installDir 'unins000.exe')) {
        throw 'Unregistered installer detected. Run setup manually.'
    }

    $running = Get-Process -Name ManboShot -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $installedExe }
    foreach ($process in $running) {
        if (-not $process.CloseMainWindow() -or -not $process.WaitForExit(2000)) {
            if (-not $process.HasExited) { Stop-Process -InputObject $process -ErrorAction Stop }
            if (-not $process.WaitForExit(5000)) { throw 'The installed application is still running.' }
        }
    }

    if ($managed) {
        $upgrade = Start-Process -FilePath $installer -ArgumentList '/VERYSILENT /NORESTART /SUPPRESSMSGBOXES' -WindowStyle Hidden -Wait -PassThru
        if ($upgrade.ExitCode) { throw "Upgrade failed: $($upgrade.ExitCode)" }
        Start-Process -FilePath $installedExe -ArgumentList '--no-admin' -WindowStyle Hidden
        Write-Output "Upgraded: $installedExe"
        return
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

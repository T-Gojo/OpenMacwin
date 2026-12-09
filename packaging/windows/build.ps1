<#
    MacWinShare - build the Windows executables and installer.

    Run this ON A WINDOWS PC, from the project root:

        powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1

    Produces:
        dist\MacWinShare\                     the program folder (both .exe files)
        dist\MacWinShare-<version>-Setup.exe  the installer, if Inno Setup is present

    PyInstaller freezes the interpreter it is running under, so it cannot
    cross-compile: a Windows build has to happen on Windows. There is no way
    round that from a Mac. If you would rather not build here, the GitHub
    Actions workflow (.github/workflows/windows-installer.yml) does exactly this
    on a hosted Windows runner and attaches the installer as an artifact.

    Inno Setup 6.3 or newer is needed for the installer step. Without it the
    program folder is still built and can be copied to the PC by hand.
        winget install JRSoftware.InnoSetup
#>

[CmdletBinding()]
param(
    # Skip the installer step even if Inno Setup is available.
    [switch]$NoInstaller,
    # Reuse whatever is already in build\ and dist\ instead of clearing them.
    [switch]$Incremental
)

$ErrorActionPreference = 'Stop'

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent (Split-Path -Parent $Here)

function Head($msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Say($msg)  { Write-Host "  $msg" }
function Warn($msg) { Write-Host "  ! $msg" -ForegroundColor Yellow }
function Die($msg)  { Write-Host "  x $msg" -ForegroundColor Red; exit 1 }

Write-Host "MacWinShare Windows build" -ForegroundColor Green
Say "project: $Root"

if (-not $IsWindows -and $PSVersionTable.PSEdition -eq 'Core') {
    Die "This must run on Windows. PyInstaller cannot cross-compile."
}

# ------------------------------------------------------------------ python
Head "Locating Python"
$python = $null
foreach ($candidate in @('py', 'python', 'python3')) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    $version = & $candidate -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -ne 0) { continue }
    $parts = $version.Split('.')
    if ([int]$parts[0] -ge 3 -and [int]$parts[1] -ge 9) {
        $python = (& $candidate -c "import sys; print(sys.executable)")
        Say "found Python $version at $python"
        break
    }
}
if (-not $python) {
    Die "Python 3.9+ is required to BUILD (the finished .exe needs nothing installed)."
}

# ------------------------------------------------------------------ venv
# A dedicated build venv keeps PyInstaller and its hooks away from the system
# interpreter, and makes the bundle's contents reproducible.
Head "Build environment"
$venv = Join-Path $Root '.venv-build'
$venvPy = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    Say "creating $venv"
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0) { Die "could not create the build virtualenv" }
} else {
    Say "reusing $venv"
}

& $venvPy -m pip install --upgrade --quiet --disable-pip-version-check pip
& $venvPy -m pip install --quiet --disable-pip-version-check -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Die "installing runtime dependencies failed" }
& $venvPy -m pip install --quiet --disable-pip-version-check "pyinstaller>=6.0"
if ($LASTEXITCODE -ne 0) { Die "installing PyInstaller failed" }
Say "cryptography, Pillow and PyInstaller are ready"

# ------------------------------------------------------------------ version
Head "Version resource"
& $venvPy (Join-Path $Here 'make_version_info.py')
if ($LASTEXITCODE -ne 0) { Die "could not write version_info.txt" }

$appVersion = & $venvPy -c @"
import re, pathlib
text = pathlib.Path(r'$Root', 'macwinshare', '__init__.py').read_text(encoding='utf-8')
print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', text).group(1))
"@
Say "building version $appVersion"

# ------------------------------------------------------------------ freeze
Head "Freezing with PyInstaller"
Push-Location $Root
try {
    $pyiArgs = @('--noconfirm', '--distpath', 'dist', '--workpath', 'build')
    if (-not $Incremental) { $pyiArgs += '--clean' }
    $pyiArgs += (Join-Path 'packaging' 'windows\MacWinShare.spec')

    & $venvPy -m PyInstaller @pyiArgs
    if ($LASTEXITCODE -ne 0) { Die "PyInstaller failed. See the output above." }
} finally {
    Pop-Location
}

$programDir = Join-Path $Root 'dist\MacWinShare'
foreach ($exe in @('MacWinShare.exe', 'mws.exe')) {
    $path = Join-Path $programDir $exe
    if (-not (Test-Path $path)) { Die "expected $exe in $programDir but it is missing" }
    Say "built $exe"
}

# ------------------------------------------------------------------ smoke test
# Catches the classic frozen-build failure: a platform backend that PyInstaller
# did not pull in, which otherwise shows up as a daemon that syncs nothing.
Head "Smoke test"
$mws = Join-Path $programDir 'mws.exe'
& $mws --version
if ($LASTEXITCODE -ne 0) { Die "mws.exe could not report its version" }

& $mws doctor
if ($LASTEXITCODE -ne 0) {
    Warn "diagnostics reported problems - review them above before shipping this build"
} else {
    Say "diagnostics passed"
}

# ------------------------------------------------------------------ installer
if ($NoInstaller) {
    Head "Installer skipped (-NoInstaller)"
} else {
    Head "Installer"
    $iscc = $null
    foreach ($guess in @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )) {
        if (Test-Path $guess) { $iscc = $guess; break }
    }
    if (-not $iscc) {
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) { $iscc = $cmd.Source }
    }

    if (-not $iscc) {
        Warn "Inno Setup was not found, so no installer was built."
        Warn "Install it with:  winget install JRSoftware.InnoSetup"
        Warn "The program folder is still usable: $programDir"
    } else {
        Say "using $iscc"
        & $iscc "/DAppVersion=$appVersion" (Join-Path $Here 'installer.iss')
        if ($LASTEXITCODE -ne 0) { Die "Inno Setup failed. See the output above." }
        $setup = Join-Path $Root "dist\MacWinShare-$appVersion-Setup.exe"
        Say "built $setup"
    }
}

Head "Done"
Say "program folder: $programDir"
$setup = Join-Path $Root "dist\MacWinShare-$appVersion-Setup.exe"
if (Test-Path $setup) {
    Say "installer:      $setup"
    Say ""
    Say "Run the installer on any Windows PC. It asks for the pairing code, opens"
    Say "the firewall, starts at sign-in, and needs no Python on the target."
}

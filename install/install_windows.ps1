<#
    MacWinShare - Windows installer

    Usage (from the MacWinShare folder):
        powershell -ExecutionPolicy Bypass -File install\install_windows.ps1

    Add -Elevate to also open the firewall for the daemon (needs admin).
#>

[CmdletBinding()]
param(
    [switch]$Elevate,
    [switch]$NoAutostart
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot   # the folder holding run.py

function Say($msg)  { Write-Host "  $msg" }
function Head($msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "  ! $msg" -ForegroundColor Yellow }
function Die($msg)  { Write-Host "  x $msg" -ForegroundColor Red; exit 1 }

Write-Host "MacWinShare installer (Windows)" -ForegroundColor Green
Say "project: $Root"

# ---------------------------------------------------------------- python
Head "Locating Python"
$python = $null
foreach ($candidate in @('python', 'python3', 'py')) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) {
        $version = & $candidate -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $parts = $version.Split('.')
            if ([int]$parts[0] -ge 3 -and [int]$parts[1] -ge 8) {
                $python = (& $candidate -c "import sys; print(sys.executable)")
                Say "found Python $version at $python"
                break
            }
        }
    }
}
if (-not $python) {
    Die "Python 3.8+ is required. Install it from https://python.org (tick 'Add to PATH')."
}

# ---------------------------------------------------------------- deps
Head "Installing dependencies"
& $python -m pip install --user --upgrade --quiet --disable-pip-version-check `
    -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Die "pip install failed. See the output above." }
Say "cryptography and Pillow are installed"

# ---------------------------------------------------------------- firewall
Head "Firewall"
$isAdmin = ([Security.Principal.WindowsPrincipal] `
    [Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

$rules = @(
    @{ Name = 'MacWinShare (TCP)';           Protocol = 'TCP'; Port = 45789 }
    @{ Name = 'MacWinShare discovery (UDP)'; Protocol = 'UDP'; Port = 45788 }
)

if ($isAdmin) {
    foreach ($rule in $rules) {
        $existing = Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue
        if ($existing) {
            Say "rule already present: $($rule.Name)"
        } else {
            New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Action Allow `
                -Protocol $rule.Protocol -LocalPort $rule.Port -Profile Private, Domain | Out-Null
            Say "allowed inbound $($rule.Protocol) $($rule.Port) on private networks"
        }
    }
} elseif ($Elevate) {
    Warn "-Elevate needs an already-elevated PowerShell."
    Warn "Right-click PowerShell, 'Run as Administrator', then re-run this script."
} else {
    Warn "Not running as Administrator, so the firewall was left alone."
    Warn "Windows will show a 'Allow Python to communicate' prompt the first time"
    Warn "the daemon starts - tick Private networks and click Allow."
    Warn "Or re-run this script as Administrator to add the rules up front."
}

# ---------------------------------------------------------------- checks
Head "Checking the setup"
& $python (Join-Path $Root 'run.py') doctor
$doctorCode = $LASTEXITCODE

# ---------------------------------------------------------------- autostart
if (-not $NoAutostart) {
    Head "Enabling start at login"
    & $python (Join-Path $Root 'run.py') autostart install
}

# ---------------------------------------------------------------- pairing
Head "Pairing code for this device"
& $python (Join-Path $Root 'run.py') pair

Head "Next steps"
Say '1. Set the same pairing code on both machines. Using the code above:'
Say '     on the Mac:    ./mws pair "<CODE>"'
Say '   or take the Mac code and set it here:'
Say '     .\mws pair "<CODE>"'
Say ''
Say '2. Start it. Autostart only takes effect at your next login, so either'
Say '   sign out and back in, or start it in the background now with:'
Say '     wscript "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\MacWinShare.vbs"'
Say ''
Say '   (".\mws start" also works but holds the window open - closing it stops'
Say '    the daemon. Use that only when you want to watch the log.)'
Say ''
Say '3. Confirm both machines print the SAME fingerprint:'
Say '     .\mws status'
Say ''
Say '4. Confirm they can see each other:'
Say '     .\mws peers'
Say ''
Say 'Then copy on either machine and paste on the other.'
Say 'Windows will ask to allow Python on the network - tick Private networks.'
Say ''
Say 'Full walkthrough and troubleshooting:  docs\WINDOWS.md'
if ($doctorCode -ne 0) {
    Warn "The diagnostics reported problems - scroll up and fix those first."
}

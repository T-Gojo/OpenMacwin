# MacWinShare Fleet: one-time setup for a Windows 10/11 PC.
#
# Run once as administrator (Install-Windows.cmd does the elevation, or paste the
# one-line command from `mws fleet enroll` into an administrator PowerShell).
# Afterwards the Mac reaches this PC over SSH with its own key and never needs a
# password or a UAC prompt again:
#
#   * OpenSSH Server installed, started, set to start with Windows
#   * PowerShell ExecutionPolicy set to RemoteSigned so scripts never block
#   * a firewall rule for private LANs and Tailscale (port 22)
#   * the Mac's key authorised (administrators_authorized_keys for admin users,
#     so remote sessions are already elevated)
#   * a scheduled task "\MWSFleet\Session" that runs jobs elevated in the signed-in
#     desktop session, for anything that needs the desktop or the GPU driver
#   * optional bidirectional key + `mac` command if bidirectional mode is chosen
#   * C:\ProgramData\MWSFleet\device.json, the PC's fleet identity
#
# The enrollment arrives as $MWSFleetEnroll (served one-liner) or enroll.json
# next to this script. Keep this file ASCII: the one-liner checks its hash.

function Install-MWSFleet {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $quiet = [bool](Get-Variable -Name MWSFleetQuiet -ValueOnly -ErrorAction SilentlyContinue)
    $oneClick = [bool](Get-Variable -Name MWSFleetOneClick -ValueOnly -ErrorAction SilentlyContinue)
    $interactive = (-not $quiet) -and ($Host.Name -eq 'ConsoleHost') -and ([Environment]::UserInteractive)

    function Step([string]$m) { Write-Host "==> $m" -ForegroundColor Cyan }
    function Ok([string]$m) { Write-Host "    $m" -ForegroundColor Green }
    function Warn([string]$m) { Write-Host "    $m" -ForegroundColor Yellow }
    function Clean-DeviceName([string]$s) {
        $n = ($s.Trim().ToLowerInvariant() -replace '[^a-z0-9._-]+', '-').Trim('-', '.')
        if ($n.Length -gt 40) { $n = $n.Substring(0, 40) }
        return $n
    }
    function Sha256Hex([string]$s) {
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $bytes = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($s))
            return -join ($bytes | ForEach-Object { $_.ToString('x2') })
        } finally { $sha.Dispose() }
    }

    # ---- enrollment -------------------------------------------------------------
    $raw = Get-Variable -Name MWSFleetEnroll -ValueOnly -ErrorAction SilentlyContinue
    if (-not $raw) {
        $here = $PSScriptRoot
        if (-not $here -and $PSCommandPath) { $here = Split-Path -Parent $PSCommandPath }
        $file = if ($here) { Join-Path $here 'enroll.json' } else { $null }
        if (-not $file -or -not (Test-Path -LiteralPath $file)) {
            throw 'enroll.json not found. Unzip the whole package first, then run Install-Windows.cmd.'
        }
        $raw = Get-Content -LiteralPath $file -Raw
    }
    $cfg = $raw | ConvertFrom-Json

    $root = Join-Path $env:ProgramData 'MWSFleet'
    $existingPath = Join-Path $root 'device.json'
    $existing = $null
    if (Test-Path -LiteralPath $existingPath) {
        try { $existing = Get-Content -LiteralPath $existingPath -Raw | ConvertFrom-Json } catch { }
    }

    $presetName = if ($env:MWSF_ARG_NAME) { [string]$env:MWSF_ARG_NAME } else { [string]$cfg.name }
    $defaultName = if ($presetName -and $presetName -ne 'auto') { Clean-DeviceName $presetName }
        elseif ($existing -and $existing.name) { Clean-DeviceName ([string]$existing.name) }
        else { Clean-DeviceName $env:COMPUTERNAME }
    if (-not $defaultName) { $defaultName = 'windows-pc' }

    $cfgMode = if ($env:MWSF_ARG_MODE -in @('one-way', 'bidirectional')) { [string]$env:MWSF_ARG_MODE } else { [string]$cfg.mode }
    $defaultMode = if ($existing -and ($existing.mode -in @('one-way', 'bidirectional'))) { [string]$existing.mode }
        elseif ($cfg.PSObject.Properties['default_mode'] -and ($cfg.default_mode -in @('one-way', 'bidirectional'))) { [string]$cfg.default_mode }
        else { 'one-way' }

    # ---- one-click native GUI dialog (before UAC if mode is 'ask') --------------
    $guiChosenMode = ''
    $guiChosenName = ''
    if ($oneClick -and (-not $quiet) -and ($cfgMode -eq 'ask') -and ([Environment]::UserInteractive)) {
        try {
            Add-Type -AssemblyName System.Windows.Forms
            Add-Type -AssemblyName System.Drawing
            [System.Windows.Forms.Application]::EnableVisualStyles()
            $form = New-Object System.Windows.Forms.Form
            $form.Text = 'MacWinShare Fleet - One-Click Setup'
            $form.Size = New-Object System.Drawing.Size(470, 265)
            $form.StartPosition = 'CenterScreen'
            $form.FormBorderStyle = 'FixedDialog'
            $form.MaximizeBox = $false
            $form.MinimizeBox = $false
            $form.TopMost = $true
            $form.Font = New-Object System.Drawing.Font('Segoe UI', 9.5)

            $lblTitle = New-Object System.Windows.Forms.Label
            $lblTitle.Text = "Connect this PC to $($cfg.mac.name)"
            $lblTitle.Font = New-Object System.Drawing.Font('Segoe UI Semibold', 12.5)
            $lblTitle.Location = New-Object System.Drawing.Point(20, 16)
            $lblTitle.Size = New-Object System.Drawing.Size(420, 28)
            $form.Controls.Add($lblTitle)

            $lblSub = New-Object System.Windows.Forms.Label
            $lblSub.Text = 'One-time Administrator setup (SSH, desktop runner, file sync & GPU).'
            $lblSub.ForeColor = [System.Drawing.Color]::FromArgb(90, 95, 105)
            $lblSub.Location = New-Object System.Drawing.Point(22, 46)
            $lblSub.Size = New-Object System.Drawing.Size(420, 22)
            $form.Controls.Add($lblSub)

            $lblName = New-Object System.Windows.Forms.Label
            $lblName.Text = 'Device name on Mac:'
            $lblName.Location = New-Object System.Drawing.Point(22, 82)
            $lblName.Size = New-Object System.Drawing.Size(145, 24)
            $form.Controls.Add($lblName)

            $txtName = New-Object System.Windows.Forms.TextBox
            $txtName.Text = $defaultName
            $txtName.Location = New-Object System.Drawing.Point(170, 79)
            $txtName.Size = New-Object System.Drawing.Size(255, 26)
            $form.Controls.Add($txtName)

            $btnOne = New-Object System.Windows.Forms.Button
            $btnOne.Text = "One-Way Setup`r`n(Mac controls this PC)"
            $btnOne.Location = New-Object System.Drawing.Point(22, 125)
            $btnOne.Size = New-Object System.Drawing.Size(195, 62)
            $btnOne.Add_Click({ $script:picked = 'one-way'; $form.DialogResult = 'OK'; $form.Close() })
            $form.Controls.Add($btnOne)

            $btnBi = New-Object System.Windows.Forms.Button
            $btnBi.Text = "Bidirectional Setup`r`n(Mac <-> this PC)"
            $btnBi.Location = New-Object System.Drawing.Point(230, 125)
            $btnBi.Size = New-Object System.Drawing.Size(195, 62)
            $btnBi.Add_Click({ $script:picked = 'bidirectional'; $form.DialogResult = 'OK'; $form.Close() })
            $form.Controls.Add($btnBi)

            $form.AcceptButton = if ($defaultMode -eq 'bidirectional') { $btnBi } else { $btnOne }
            $script:picked = ''
            $res = $form.ShowDialog()
            if ($res -ne 'OK' -or -not $script:picked) { return }
            $guiChosenMode = $script:picked
            $cleanedGui = Clean-DeviceName $txtName.Text
            $guiChosenName = if ($cleanedGui) { $cleanedGui } else { $defaultName }
            $cfgMode = $guiChosenMode
            $presetName = $guiChosenName
            $defaultName = $guiChosenName
        } catch { }
    }

    # ---- elevation --------------------------------------------------------------
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        if ($env:MWSF_SELF -and (Test-Path -LiteralPath $env:MWSF_SELF)) {
            Write-Host 'Asking Windows for administrator rights (one-time setup)...'
            $selfEsc = $env:MWSF_SELF.Replace("'", "''")
            $mEsc = (if ($guiChosenMode) { $guiChosenMode } elseif ($cfgMode -in @('one-way','bidirectional')) { $cfgMode } else { '' }).Replace("'", "''")
            $nEsc = (if ($guiChosenName) { $guiChosenName } else { $defaultName }).Replace("'", "''")
            $bootCmd = "`$env:MWSF_SELF='$selfEsc'; `$env:MWSF_ARG_MODE='$mEsc'; `$env:MWSF_ARG_NAME='$nEsc'; `$raw=[IO.File]::ReadAllText(`$env:MWSF_SELF,[Text.Encoding]::UTF8); Invoke-Expression `$raw.Substring(`$raw.IndexOf('# === MWSFLEET_PS_START ==='))"
            Start-Process -FilePath powershell.exe -Verb RunAs -ArgumentList @(
                '-STA', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $bootCmd)
            return
        }
        if ($PSCommandPath) {
            Write-Host 'Asking Windows for administrator rights (one-time setup)...'
            Start-Process -FilePath powershell.exe -Verb RunAs -ArgumentList @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
            return
        }
        throw 'Run this in an administrator PowerShell (Win+X, then Terminal (Admin)).'
    }

    # ---- device id, name & control direction ------------------------------------
    $deviceId = [string]$cfg.device_id
    if (-not $deviceId -or $deviceId -eq 'auto') {
        $deviceId = if ($existing -and $existing.id) { [string]$existing.id } else {
            [Guid]::NewGuid().ToString('N').Substring(0, 12)
        }
    }

    Write-Host ''
    Write-Host "MacWinShare Fleet - One-Time Device Setup (connecting to $($cfg.mac.name))" -ForegroundColor White
    Write-Host '------------------------------------------------------------------------' -ForegroundColor DarkGray

    $deviceName = $defaultName
    if ($interactive -and (-not $oneClick) -and (-not $presetName -or $presetName -eq 'auto')) {
        $ans = Read-Host "Device name on your Mac [$defaultName]"
        if ($ans -and $ans.Trim()) {
            $cleaned = Clean-DeviceName $ans
            if ($cleaned) { $deviceName = $cleaned }
        }
    }

    $chosenMode = if ($cfgMode -in @('one-way', 'bidirectional')) { $cfgMode } else { $defaultMode }
    if ($cfgMode -eq 'ask' -and $interactive -and (-not $oneClick)) {
        $defNum = if ($defaultMode -eq 'bidirectional') { '2' } else { '1' }
        Write-Host ''
        Write-Host "Choose control mode with $($cfg.mac.name):" -ForegroundColor White
        Write-Host '  [1] One-way       - Only your Mac controls this PC (this PC cannot SSH back into Mac)'
        Write-Host '  [2] Bidirectional - Both ways: Mac controls this PC AND this PC can run `mac` / `ssh mac`'
        $choice = (Read-Host "Select 1 or 2 [$defNum]").Trim().ToLowerInvariant()
        if ($choice -eq '2' -or $choice -eq 'bidirectional' -or $choice -eq 'bi') {
            $chosenMode = 'bidirectional'
        } elseif ($choice -eq '1' -or $choice -eq 'one-way' -or $choice -eq 'oneway') {
            $chosenMode = 'one-way'
        }
    }

    Write-Host ''
    Write-Host "Device : $deviceName ($env:COMPUTERNAME)" -ForegroundColor White
    Write-Host "Control: $chosenMode" -ForegroundColor White
    Write-Host ''

    # ---- which account the Mac will sign in as ----------------------------------
    $userName = Get-Variable -Name MWSFleetUser -ValueOnly -ErrorAction SilentlyContinue
    if (-not $userName) {
        $console = (Get-CimInstance Win32_ComputerSystem).UserName
        if ($console) { $userName = ($console -split '\\')[-1] }
    }
    if (-not $userName) {
        $owner = Get-CimInstance Win32_Process -Filter "Name='explorer.exe'" |
            Select-Object -First 1 | Invoke-CimMethod -MethodName GetOwner
        if ($owner -and $owner.User) { $userName = $owner.User }
    }
    if (-not $userName) { $userName = $env:USERNAME }
    $account = New-Object Security.Principal.NTAccount($env:COMPUTERNAME, $userName)
    try { $userSid = $account.Translate([Security.Principal.SecurityIdentifier]).Value }
    catch {
        $account = New-Object Security.Principal.NTAccount($userName)
        $userSid = $account.Translate([Security.Principal.SecurityIdentifier]).Value
    }
    $qualified = $account.Translate([Security.Principal.SecurityIdentifier]).Translate(
        [Security.Principal.NTAccount]).Value
    $profileDir = (Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $userSid } |
        Select-Object -First 1).LocalPath
    if (-not $profileDir) { $profileDir = Join-Path $env:SystemDrive "Users\$userName" }

    $adminSid = 'S-1-5-32-544'
    $isAdmin = $false
    try {
        $isAdmin = [bool](Get-LocalGroupMember -SID $adminSid -ErrorAction Stop |
            Where-Object { $_.SID.Value -eq $userSid })
    } catch {
        $groupName = (New-Object Security.Principal.SecurityIdentifier $adminSid).Translate(
            [Security.Principal.NTAccount]).Value.Split('\')[-1]
        $members = & net localgroup "$groupName" 2>$null
        $isAdmin = [bool]($members | Where-Object { $_.Trim() -ieq $userName -or $_.Trim() -like "*\$userName" })
    }
    Step "Remote sign-in account: $qualified$(if ($isAdmin) { ' (administrator)' } else { '' })"
    if (-not $isAdmin) { Warn 'This account is not an administrator, so remote sessions run without admin rights.' }

    # ---- script policy (so .ps1 scripts over SSH never block) -------------------
    try { Set-ExecutionPolicy -Scope LocalMachine -ExecutionPolicy RemoteSigned -Force -ErrorAction Stop } catch { }

    # ---- OpenSSH Server ---------------------------------------------------------
    Step 'OpenSSH Server'
    $svc = Get-Service sshd -ErrorAction SilentlyContinue
    if (-not $svc) {
        Ok 'Installing the Windows optional feature (this can take a few minutes)...'
        try {
            $cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
            if ($cap -and $cap.State -ne 'Installed') { Add-WindowsCapability -Online -Name $cap.Name | Out-Null }
        } catch { Warn "Optional feature install failed: $($_.Exception.Message)" }
        $svc = Get-Service sshd -ErrorAction SilentlyContinue
        if (-not $svc -and (Get-Command winget -ErrorAction SilentlyContinue)) {
            Ok 'Trying winget (Microsoft.OpenSSH.Preview)...'
            & winget install --id Microsoft.OpenSSH.Preview -e --silent --accept-package-agreements --accept-source-agreements | Out-Null
            $svc = Get-Service sshd -ErrorAction SilentlyContinue
        }
        if (-not $svc) {
            throw 'Could not install OpenSSH Server. Add it in Settings > System > Optional features, then run this again.'
        }
    }
    Set-Service sshd -StartupType Automatic
    if ((Get-Service sshd).Status -ne 'Running') { Start-Service sshd }
    Ok 'Running, starts with Windows.'

    $sshData = Join-Path $env:ProgramData 'ssh'
    $hostKeyFile = Join-Path $sshData 'ssh_host_ed25519_key.pub'
    for ($i = 0; $i -lt 30 -and -not (Test-Path -LiteralPath $hostKeyFile); $i++) { Start-Sleep -Milliseconds 500 }
    $hostKey = if (Test-Path -LiteralPath $hostKeyFile) {
        (($t = (Get-Content -LiteralPath $hostKeyFile -Raw).Trim()) -split '\s+')[0..1] -join ' '
    } else { '' }

    # ---- firewall ---------------------------------------------------------------
    Step 'Firewall'
    $rule = Get-NetFirewallRule -Name 'MWSFleet-SSH' -ErrorAction SilentlyContinue
    if ($rule) { Remove-NetFirewallRule -Name 'MWSFleet-SSH' }
    New-NetFirewallRule -Name 'MWSFleet-SSH' -DisplayName 'MacWinShare Fleet (SSH)' `
        -Direction Inbound -Protocol TCP -LocalPort 22 -Action Allow -Profile Any `
        -RemoteAddress @('LocalSubnet', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10') | Out-Null
    Ok 'Port 22 open to private LANs and Tailscale.'

    # ---- the Mac's key ----------------------------------------------------------
    Step "Authorising $($cfg.mac.name)'s key"
    $utf8 = New-Object Text.UTF8Encoding($false)
    function Add-KeyLine([string]$path, [string]$line) {
        $body = ($line -split '\s+')[1]
        $text = if (Test-Path -LiteralPath $path) { [IO.File]::ReadAllText($path) } else { '' }
        if ($text -match [regex]::Escape($body)) { return $false }
        if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) { $text += "`r`n" }
        [IO.File]::WriteAllText($path, $text + $line + "`r`n", $utf8)
        return $true
    }
    $dotSsh = Join-Path $profileDir '.ssh'
    New-Item -ItemType Directory -Force -Path $dotSsh | Out-Null
    & icacls.exe $dotSsh /inheritance:r /grant "*${userSid}:(OI)(CI)F" /grant '*S-1-5-18:(OI)(CI)F' /grant '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    & icacls.exe $dotSsh /setowner "$qualified" | Out-Null

    $sshdConfig = Join-Path $sshData 'sshd_config'
    $adminBlock = (Test-Path -LiteralPath $sshdConfig) -and
        ((Get-Content -LiteralPath $sshdConfig) -match '^\s*Match\s+Group\s+administrators')
    if ($isAdmin -and $adminBlock) {
        $keys = Join-Path $sshData 'administrators_authorized_keys'
        $added = Add-KeyLine $keys $cfg.pubkey
        & icacls.exe $keys /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null
    } else {
        $keys = Join-Path $dotSsh 'authorized_keys'
        $added = Add-KeyLine $keys $cfg.pubkey
        & icacls.exe $keys /inheritance:r /grant "*${userSid}:F" /grant '*S-1-5-18:F' /grant '*S-1-5-32-544:F' | Out-Null
        & icacls.exe $keys /setowner "$qualified" | Out-Null
    }
    Ok $(if ($added) { "Added to $keys" } else { "Already in $keys" })

    # ---- desktop-session runner -------------------------------------------------
    Step 'Desktop session runner'
    foreach ($d in @($root, (Join-Path $root 'queue'), (Join-Path $root 'out'))) {
        New-Item -ItemType Directory -Force -Path $d | Out-Null
    }
    & icacls.exe $root /inheritance:r /grant '*S-1-5-32-544:(OI)(CI)F' /grant '*S-1-5-18:(OI)(CI)F' `
        /grant "*${userSid}:(OI)(CI)M" | Out-Null
    $build = [Environment]::OSVersion.Version.Build
    $headless = $build -ge 17763
    $launch = if ($headless) {
        "Start-Process -FilePath conhost.exe -WindowStyle Hidden -ArgumentList @('--headless','powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('`"' + `$run + '`"'))"
    } else {
        "Start-Process -FilePath powershell.exe -WindowStyle Hidden -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('`"' + `$run + '`"'))"
    }
    $runner = @"
# MacWinShare Fleet desktop runner. Started by the \MWSFleet\Session task in the
# signed-in user's desktop session (elevated); starts every queued job.
`$root = Split-Path -Parent `$MyInvocation.MyCommand.Path
`$queue = Join-Path `$root 'queue'
Get-ChildItem -LiteralPath `$queue -Filter '*.job.ps1' | Sort-Object LastWriteTime | ForEach-Object {
    `$id = `$_.Name -replace '\.job\.ps1$', ''
    `$run = Join-Path `$queue (`$id + '.run.ps1')
    try { Move-Item -LiteralPath `$_.FullName -Destination `$run -ErrorAction Stop } catch { return }
    $launch
}
"@
    [IO.File]::WriteAllText((Join-Path $root 'runner.ps1'), $runner, $utf8)
    $taskExe = if ($headless) { 'conhost.exe' } else { 'powershell.exe' }
    $taskArgs = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$root\runner.ps1`""
    if ($headless) { $taskArgs = "--headless powershell.exe $taskArgs" }
    $action = New-ScheduledTaskAction -Execute $taskExe -Argument $taskArgs
    $principal = New-ScheduledTaskPrincipal -UserId $qualified -LogonType Interactive -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances Parallel
    Register-ScheduledTask -TaskPath '\MWSFleet\' -TaskName 'Session' -Action $action `
        -Principal $principal -Settings $settings -Force | Out-Null
    Ok "Task \MWSFleet\Session runs jobs on $userName's desktop$(if ($isAdmin) { ', elevated' } else { '' })."

    # ---- control direction (reverse SSH client if bidirectional) ----------------
    $devicePubKey = ''
    $revKey = Join-Path $dotSsh 'mws_fleet_ed25519'
    $revKh = Join-Path $dotSsh 'mws_fleet_known_hosts'
    $sshCfg = Join-Path $dotSsh 'config'
    $binDir = Join-Path $profileDir '.mws-fleet\bin'
    $macCmd = Join-Path $binDir 'mac.cmd'
    if ($chosenMode -eq 'bidirectional') {
        Step "Bidirectional access (this PC -> $($cfg.mac.name))"
        if (-not (Test-Path -LiteralPath $revKey)) {
            & ssh-keygen.exe -q -t ed25519 -N '""' -C "mws-fleet-device:$deviceId" -f $revKey | Out-Null
        }
        $devicePubKey = (Get-Content -LiteralPath "$revKey.pub" -Raw).Trim()
        $macHost = if ($cfg.mac.ips -and $cfg.mac.ips.Count -gt 0) { $cfg.mac.ips[0] } else { $cfg.mac.mdns }
        $macUser = if ($cfg.mac.PSObject.Properties['user'] -and $cfg.mac.user) { $cfg.mac.user } else { 'mac' }
        $macHk = if ($cfg.mac.PSObject.Properties['host_key']) { [string]$cfg.mac.host_key } else { '' }
        if ($macHk) {
            [IO.File]::WriteAllText($revKh, "mwsfleet-mac $macHk`n", $utf8)
        }
        $strictLine = if ($macHk) { "  HostKeyAlias mwsfleet-mac`r`n  UserKnownHostsFile ~/.ssh/mws_fleet_known_hosts`r`n  StrictHostKeyChecking yes" } else { "  StrictHostKeyChecking accept-new" }
        $block = @(
            '# >>> mws-fleet (managed by the Mac; do not edit) >>>'
            "Host mac"
            "  HostName $macHost"
            "  User $macUser"
            '  IdentityFile ~/.ssh/mws_fleet_ed25519'
            '  IdentitiesOnly yes'
            $strictLine
            '  ServerAliveInterval 15'
            '# <<< mws-fleet <<<'
            ''
        ) -join "`r`n"
        $oldCfg = if (Test-Path -LiteralPath $sshCfg) { [IO.File]::ReadAllText($sshCfg) } else { '' }
        $oldCfg = [regex]::Replace($oldCfg, '(?s)# >>> mws-fleet.*?# <<< mws-fleet <<<\r?\n?', '')
        [IO.File]::WriteAllText($sshCfg, $block + $oldCfg, $utf8)
        New-Item -ItemType Directory -Force -Path $binDir | Out-Null
        $cmdBody = "@echo off`r`nrem MacWinShare Fleet: connect to $($cfg.mac.name)`r`nif `"%~1`"==`"`" (ssh mac) else (ssh -n mac %*)`r`n"
        [IO.File]::WriteAllText($macCmd, $cmdBody, $utf8)
        & icacls.exe (Join-Path $profileDir '.mws-fleet') /grant "*${userSid}:(OI)(CI)F" /T | Out-Null
        & icacls.exe $dotSsh /grant "*${userSid}:(OI)(CI)F" /T | Out-Null
        $envReg = if (Test-Path "Registry::HKEY_USERS\$userSid\Environment") { "Registry::HKEY_USERS\$userSid\Environment" } else { 'HKCU:\Environment' }
        try {
            $curPath = (Get-ItemProperty -Path $envReg -Name Path -ErrorAction SilentlyContinue).Path
            if (-not $curPath) { $curPath = '' }
            if (($curPath -split ';') -notcontains $binDir) {
                Set-ItemProperty -Path $envReg -Name Path -Value (($curPath.TrimEnd(';') + ';' + $binDir).TrimStart(';'))
            }
        } catch { }
        Ok 'Prepared `mac` (`ssh mac`) key; your Mac will authorise it on connect.'
    } else {
        if (Test-Path -LiteralPath $sshCfg) {
            $oldCfg = [IO.File]::ReadAllText($sshCfg)
            $newCfg = [regex]::Replace($oldCfg, '(?s)# >>> mws-fleet.*?# <<< mws-fleet <<<\r?\n?', '')
            if ($newCfg -ne $oldCfg) { [IO.File]::WriteAllText($sshCfg, $newCfg, $utf8) }
        }
        Remove-Item -Force -ErrorAction SilentlyContinue $revKey, "$revKey.pub", $revKh, $macCmd
    }

    # ---- power ------------------------------------------------------------------
    if ($cfg.keep_awake) {
        Step 'Power'
        & powercfg.exe /change standby-timeout-ac 0 | Out-Null
        & powercfg.exe /change hibernate-timeout-ac 0 | Out-Null
        Ok 'Never sleeps while plugged in.'
    }

    # ---- identity ---------------------------------------------------------------
    $tokenHash = if ($cfg.token) { Sha256Hex ([string]$cfg.token) } else { '' }
    $device = [ordered]@{
        v = 1; id = $deviceId; name = $deviceName; mode = $chosenMode
        mac = $cfg.mac.name; user = $userName; token_hash = $tokenHash
        enrolled_at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    }
    [IO.File]::WriteAllText($existingPath, ($device | ConvertTo-Json -Compress), $utf8)

    # ---- hardware preview (NVIDIA GPU if present) -------------------------------
    $smi = (Get-Command nvidia-smi -ErrorAction SilentlyContinue).Source
    if (-not $smi) {
        foreach ($p in @("$env:SystemRoot\System32\nvidia-smi.exe", "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe")) {
            if (Test-Path -LiteralPath $p) { $smi = $p; break }
        }
    }
    if ($smi) {
        $gpuNames = @(& $smi --query-gpu=name,memory.total --format=csv,noheader 2>$null)
        if ($gpuNames.Count -gt 0) {
            Step "NVIDIA GPU detected: $($gpuNames -join '; ')"
        }
    }

    # ---- tell the Mac -----------------------------------------------------------
    $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
        Select-Object -ExpandProperty IPAddress)
    $macs = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object Status -eq 'Up' |
        ForEach-Object { $_.MacAddress -replace '-', ':' })
    $os = Get-CimInstance Win32_OperatingSystem
    $hello = [ordered]@{
        token = $cfg.token; device_id = $deviceId; name = $deviceName; mode = $chosenMode
        os = 'windows'; os_version = "$($os.Caption) $($os.Version)"; hostname = $env:COMPUTERNAME
        user = $userName; admin = $isAdmin; ips = $ips; macs = $macs; host_key = $hostKey
        device_pubkey = $devicePubKey
    } | ConvertTo-Json -Compress
    $told = $false
    if (-not (Get-Variable -Name MWSFleetNoCallback -ValueOnly -ErrorAction SilentlyContinue) -and $cfg.mac.port -gt 0) {
        $targets = @($cfg.mac.ips) + @($cfg.mac.mdns) | Where-Object { $_ }
        foreach ($t in $targets) {
            try {
                Invoke-RestMethod -Uri "http://${t}:$($cfg.mac.port)/f/$($cfg.token)/hello" -Method Post `
                    -Body $hello -ContentType 'application/json' -TimeoutSec 45 | Out-Null
                $told = $true; break
            } catch { }
        }
    }

    Write-Host ''
    Write-Host 'Done. This PC is ready for your Mac (no further permission prompts needed).' -ForegroundColor Green
    if ($told) {
        Write-Host "Connected! Your Mac registered this PC as '$deviceName' ($chosenMode)."
    } elseif (-not (Get-Variable -Name MWSFleetNoCallback -ValueOnly -ErrorAction SilentlyContinue)) {
        Write-Host 'When you are back on your Mac, run:' -ForegroundColor Yellow
        Write-Host '    mws fleet discover'
        Write-Host "  (or directly: mws fleet adopt $($ips | Select-Object -First 1) --user $userName --name $deviceName --mode $chosenMode)"
    }
    if ($oneClick -and $interactive) {
        Write-Host ''
        Write-Host 'Closing automatically in 4 seconds...' -ForegroundColor DarkGray
        Start-Sleep -Seconds 4
    } elseif ($interactive) {
        [void](Read-Host 'Press Enter to close')
    }
}

try { Install-MWSFleet }
catch {
    Write-Host "Setup failed: $($_.Exception.Message)" -ForegroundColor Red
    if (-not (Get-Variable -Name MWSFleetQuiet -ValueOnly -ErrorAction SilentlyContinue) -and $Host.Name -eq 'ConsoleHost') {
        [void](Read-Host 'Press Enter to close')
    }
    if (Get-Variable -Name MWSFleetQuiet -ValueOnly -ErrorAction SilentlyContinue) { exit 1 }
}

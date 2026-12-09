# MacWinShare Fleet: system report for a Windows device, printed as one JSON line.
# Sent over SSH by `mws fleet info`; reads only, changes nothing.
$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'

function Num($v, $digits = 0) { if ($null -eq $v -or "$v" -eq '' -or "$v" -match 'N/A|Not Supported') { return $null }; [math]::Round([double]$v, $digits) }

$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$cpus = @(Get-CimInstance Win32_Processor)
$load = ($cpus | Measure-Object -Property LoadPercentage -Average).Average

$report = [ordered]@{}
$report.os = [ordered]@{
    family = 'windows'; name = $os.Caption; version = $os.Version; build = $os.BuildNumber
    arch = $os.OSArchitecture
}
$report.host = [ordered]@{
    hostname = $env:COMPUTERNAME; model = $cs.Model; manufacturer = $cs.Manufacturer
    user = $cs.UserName; uptime_s = [int]((Get-Date) - $os.LastBootUpTime).TotalSeconds
}
$report.cpu = [ordered]@{
    name = ($cpus[0].Name -replace '\s+', ' ').Trim()
    cores = [int](($cpus | Measure-Object -Property NumberOfCores -Sum).Sum)
    threads = [int](($cpus | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum)
    load_pct = Num $load
}
$report.mem = [ordered]@{
    total_mb = Num ($os.TotalVisibleMemorySize / 1KB)
    used_mb = Num (($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1KB)
}
$report.disks = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object {
    [ordered]@{ mount = $_.DeviceID; fs = $_.FileSystem; total_gb = Num ($_.Size / 1GB) 1; free_gb = Num ($_.FreeSpace / 1GB) 1 }
})

$gpus = @()
$regVram = @{}
Get-ItemProperty 'HKLM:\SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' |
    ForEach-Object { if ($_.'HardwareInformation.qwMemorySize') { $regVram[$_.DriverDesc] = [double]$_.'HardwareInformation.qwMemorySize' } }
foreach ($v in Get-CimInstance Win32_VideoController) {
    $vram = if ($regVram.ContainsKey($v.Name)) { $regVram[$v.Name] } else { [double]$v.AdapterRAM }
    $vendor = switch -Regex ($v.Name) { 'NVIDIA' { 'nvidia' } 'AMD|Radeon' { 'amd' } 'Intel' { 'intel' } default { 'other' } }
    $gpus += [ordered]@{ name = $v.Name; vendor = $vendor; driver = $v.DriverVersion; vram_mb = Num ($vram / 1MB) }
}
$report.gpus = $gpus

$smi = (Get-Command nvidia-smi -ErrorAction SilentlyContinue).Source
if (-not $smi) {
    foreach ($p in @("$env:SystemRoot\System32\nvidia-smi.exe", "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe")) {
        if (Test-Path -LiteralPath $p) { $smi = $p; break }
    }
}
$report.nvidia = $null
if ($smi) {
    $rows = & $smi --query-gpu=index,name,uuid,driver_version,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits
    $head = (& $smi) -join "`n"
    $cuda = if ($head -match 'CUDA Version:\s*([\d.]+)') { $Matches[1] } else { $null }
    $list = @(foreach ($r in $rows) {
        $f = $r -split ',\s*'
        if ($f.Count -lt 10) { continue }
        [ordered]@{ index = [int]$f[0]; name = $f[1]; uuid = $f[2]; driver = $f[3]
            mem_total_mb = Num $f[4]; mem_used_mb = Num $f[5]; util_pct = Num $f[6]; temp_c = Num $f[7]
            power_w = Num $f[8] 1; power_limit_w = Num $f[9] 1 }
    })
    $procs = @(foreach ($r in (& $smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits)) {
        $f = $r -split ',\s*'
        if ($f.Count -lt 4) { continue }
        [ordered]@{ gpu_uuid = $f[0]; pid = [int]$f[1]; name = (Split-Path -Leaf $f[2]); mem_mb = Num $f[3] }
    })
    $report.nvidia = [ordered]@{ smi = $smi; cuda = $cuda; gpus = $list; procs = $procs }
}

$bat = Get-CimInstance Win32_Battery | Select-Object -First 1
$report.battery = if ($bat) { [ordered]@{ pct = Num $bat.EstimatedChargeRemaining; charging = ($bat.BatteryStatus -in 2, 6, 7, 8, 9) } } else { $null }

$report.net = @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | ForEach-Object {
    $a = Get-NetAdapter -InterfaceIndex $_.InterfaceIndex
    [ordered]@{ name = $_.InterfaceAlias; ipv4 = $_.IPAddress; mac = if ($a) { $a.MacAddress -replace '-', ':' } else { $null } }
})

$cores = [math]::Max(1, $report.cpu.threads)
$before = @{}
Get-Process | ForEach-Object { if ($null -ne $_.CPU) { $before[$_.Id] = $_.CPU } }
$t0 = Get-Date
Start-Sleep -Milliseconds 800
$secs = ((Get-Date) - $t0).TotalSeconds
$report.top = @(Get-Process | Where-Object { $_.Id -ne 0 -and $null -ne $_.CPU } | ForEach-Object {
        $prev = if ($before.ContainsKey($_.Id)) { $before[$_.Id] } else { $_.CPU }
        [pscustomobject]@{ p = $_; pct = ($_.CPU - $prev) / $secs / $cores * 100 }
    } | Sort-Object pct -Descending | Select-Object -First 8 | ForEach-Object {
        [ordered]@{ name = $_.p.ProcessName; pid = $_.p.Id; cpu_pct = Num $_.pct 1; mem_mb = Num ($_.p.WorkingSet64 / 1MB) }
    })

$tools = [ordered]@{}
foreach ($t in @(@('python', 'python', '--version'), @('git', 'git', '--version'), @('nvcc', 'nvcc', '--version'), @('docker', 'docker', '--version'), @('node', 'node', '--version'))) {
    $cmd = Get-Command $t[1] -CommandType Application -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1
    if ($cmd) {
        $out = (& $cmd.Source $t[2] 2>&1 | Out-String).Trim() -split "`n" | Where-Object { $_ -match '\d' } | Select-Object -Last 1
        $tools[$t[0]] = "$out".Trim()
    }
}
if (Test-Path "$env:SystemRoot\System32\wsl.exe") { $tools.wsl = 'installed' }
$report.tools = $tools

$report | ConvertTo-Json -Depth 6 -Compress

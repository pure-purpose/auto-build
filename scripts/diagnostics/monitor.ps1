# Run in an independent process so native builds and toolchain setup are sampled too.
param([string]$dir = (Join-Path $PSScriptRoot '../../out/diagnostics'), [switch]$Once)
$ErrorActionPreference = 'Stop'
$work = if ($env:AB_ROOT) { $env:AB_ROOT } else { $env:GITHUB_WORKSPACE }
$drive = [IO.Path]::GetPathRoot($work).TrimEnd('\','/')
$stop = Join-Path $dir 'stop'
$tools = 'cl','link','lib','cc1plus','cc1','as','ld','ld.bfd','lto1','lto-wrapper','clang','clang++','clang-cl','lld','lld-link','ld.lld','ninja','7z','cmake'
try {
    $cpu = Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors
    $os = Get-CimInstance Win32_OperatingSystem
    $disks = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,FileSystem,Size,FreeSpace
    $hardware = @{
        cpu = $cpu
        windows = $os.Caption
        version = $os.Version
        ram_mib = [math]::Round($os.TotalVisibleMemorySize / 1024)
        initial_available_mib = [math]::Round($os.FreePhysicalMemory / 1024)
        avx2 = [Runtime.Intrinsics.X86.Avx2]::IsSupported
        bmi2 = [Runtime.Intrinsics.X86.Bmi2]::IsSupported
        image = $env:ImageOS
        image_version = $env:ImageVersion
        drive = $drive
        disks = $disks
        media = @(Get-PhysicalDisk -ErrorAction SilentlyContinue | Select-Object MediaType,BusType,Size)
        pagefile = @(Get-CimInstance Win32_PageFileUsage | Select-Object AllocatedBaseSize,CurrentUsage)
    }
    $hardware | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $dir 'environment.json') -Encoding utf8
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (!(Test-Path $stop) -and $timer.Elapsed.TotalHours -lt 6) {
        $begin = $timer.Elapsed.TotalSeconds
        $mem = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
        $cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
        $io = Get-CimInstance Win32_PerfFormattedData_PerfDisk_LogicalDisk -Filter "Name='$drive'"
        $raw = Get-CimInstance Win32_PerfRawData_PerfDisk_LogicalDisk -Filter "Name='$drive'"
        $page = Get-CimInstance Win32_PerfFormattedData_PerfOS_PagingFile -Filter "Name='_Total'"
        $procs = Get-Process | Where-Object { $_.ProcessName -in $tools }
        $sample = [ordered]@{
            time = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000
            cpu_pct = $cpu.PercentProcessorTime
            used_mib = $hardware.ram_mib - $mem.AvailableMBytes
            available_mib = $mem.AvailableMBytes
            commit_mib = [math]::Round($mem.CommittedBytes / 1MB)
            pagefile_pct = $page.PercentUsage
            page_reads_s = $mem.PageReadsPersec
            pages_in_s = $mem.PagesInputPersec
            pages_out_s = $mem.PagesOutputPersec
            free_mib = $io.FreeMegabytes
            queue = $io.CurrentDiskQueueLength
            read_bytes_s = $io.DiskReadBytesPersec
            write_bytes_s = $io.DiskWriteBytesPersec
            read_counter = $raw.DiskReadBytesPersec
            write_counter = $raw.DiskWriteBytesPersec
            compilers = @($procs | Where-Object { $_.ProcessName -in 'cl','cc1','cc1plus','clang','clang++','clang-cl','lto1' }).Count
        }
        foreach ($tool in $tools) {
            $group = @($procs | Where-Object ProcessName -eq $tool)
            $sample["$tool.count"] = $group.Count
            $sample["$tool.rss_mib"] = [math]::Round(($group | Measure-Object WorkingSet64 -Sum).Sum / 1MB)
        }
        [pscustomobject]$sample | Export-Csv (Join-Path $dir 'resources.csv') -Append -NoTypeInformation
        if ($Once) { break }
        while ($timer.Elapsed.TotalSeconds -lt $begin + 10 -and !(Test-Path $stop)) {
            Start-Sleep -Milliseconds 500
        }
    }
} catch {
    "$_ at $($_.InvocationInfo.PositionMessage)" | Set-Content (Join-Path $dir 'monitor-error.txt')
} finally {
    New-Item -ItemType File -Path (Join-Path $dir 'stopped') -Force | Out-Null
}

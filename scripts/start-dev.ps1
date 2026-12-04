$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$logDir = Join-Path $root 'data\dev-logs'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $backend '.venv'

function Test-Listening([int]$port) {
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    return $port -in $listeners.Port
}

function Test-CheckoutServer([int]$port, [string]$directory) {
    if (-not (Test-Listening $port)) { return $false }
    $owners = Get-NetTCPConnection -State Listen -LocalPort $port | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($owner in $owners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $owner"
        $commandLine = ([string]$proc.CommandLine).Replace('/', '\')
        $belongs = $commandLine.IndexOf($directory + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0
        if (-not $belongs -and $port -eq 8000) {
            $belongs = $commandLine.IndexOf('"' + $directory + '"', [StringComparison]::OrdinalIgnoreCase) -ge 0
        }
        if (-not $belongs) {
            throw "Port $port belongs to another process (PID $owner). Close that service before starting this checkout."
        }
    }
    return $true
}

function Start-OptionalPostgres {
    $configPath = Join-Path $root 'data\start-dev-postgres.json'
    if (-not (Test-Path -LiteralPath $configPath)) { return }
    $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    $bin = (Resolve-Path -LiteralPath (Join-Path $root $config.bin)).Path
    $cluster = (Resolve-Path -LiteralPath (Join-Path $root $config.cluster)).Path
    $port = [int]$config.port
    if ($port -lt 1 -or $port -gt 65535) { throw 'Invalid portable PostgreSQL port.' }
    $pgCtl = Join-Path $bin 'pg_ctl.exe'
    $env:PATH = $bin + ';' + $env:PATH
    & $pgCtl status -D $cluster *> $null
    if ($LASTEXITCODE -ne 0) {
        if ($LASTEXITCODE -ne 3 -or (Test-Listening $port)) {
            throw "Cannot start the configured PostgreSQL cluster on port $port."
        }
        & $pgCtl start -D $cluster -l (Join-Path $logDir 'postgres.log') -o "-h 127.0.0.1 -p $port" -w -t 45
        if ($LASTEXITCODE -ne 0) { throw 'Portable PostgreSQL failed to start. Check postgres.log.' }
    }
    & (Join-Path $bin 'pg_isready.exe') -h 127.0.0.1 -p $port -t 4 -q
    if ($LASTEXITCODE -ne 0) { throw "PostgreSQL is not ready on 127.0.0.1:$port." }
}

function Start-DevService($name, $directory, $program, $arguments, $port) {
    if (Test-CheckoutServer $port $directory) {
        Write-Host "$name already running from $directory."
        return
    }
    $process = Start-Process -FilePath $program -ArgumentList $arguments -WorkingDirectory $directory -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir "$name.log") -RedirectStandardError (Join-Path $logDir "$name.err.log")
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while (-not (Test-Listening $port)) {
        if ($process.HasExited -or [DateTime]::UtcNow -gt $deadline) {
            throw "$name did not start on port $port. See $logDir."
        }
        Start-Sleep -Milliseconds 250
    }
    [void](Test-CheckoutServer $port $directory)
    Write-Host "$name started from $directory."
}

# Both checkouts use the same two ports. Serialize rapid double-clicks through startup.
$mutex = [Threading.Mutex]::new($false, 'Local\RAGChatbotDev5173_8000')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { Write-Host 'Development startup is already in progress.'; exit 0 }
    [void](New-Item -ItemType Directory -Force -Path $logDir)
    $uv = (Get-Command uv.exe -CommandType Application).Source
    [void](Get-Command npm.cmd -CommandType Application)
    [void](Test-CheckoutServer 8000 $backend)
    [void](Test-CheckoutServer 5173 $frontend)
    Start-OptionalPostgres
    Start-DevService backend $backend $uv "run --locked python -E -m uvicorn main:app --app-dir `"$backend`" --host 127.0.0.1 --port 8000 --reload" 8000
    Start-DevService frontend $frontend $env:ComSpec '/d /c npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort' 5173
    Write-Host "Frontend http://127.0.0.1:5173   Backend http://127.0.0.1:8000   Logs $logDir"
} catch {
    Write-Host "[ERROR] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

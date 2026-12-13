$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$VenvAlembic = Join-Path $ProjectRoot ".venv\Scripts\alembic.exe"
$VenvArq = Join-Path $ProjectRoot ".venv\Scripts\arq.exe"
$EnvFile = Join-Path $ProjectRoot ".env"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Virtual environment not found at .venv. Create it and install dependencies first."
    exit 1
}

if (-not (Test-Path $EnvFile)) {
    Write-Host "[setup] .env not found, copying .env.example..."
    Copy-Item (Join-Path $ProjectRoot ".env.example") $EnvFile
}

Write-Host "[1/4] Starting PostgreSQL and Redis via Docker Compose..."
docker compose up -d db redis
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to start Docker services. Ensure Docker Desktop is running."
    exit 1
}

Write-Host "[2/4] Waiting for database and Redis healthchecks..."
$deadline = (Get-Date).AddSeconds(45)
$ready = $false
while ((Get-Date) -lt $deadline) {
    $dbHealth = (docker inspect --format "{{.State.Health.Status}}" nightwatch_db 2>$null)
    $redisHealth = (docker inspect --format "{{.State.Health.Status}}" nightwatch_redis 2>$null)
    if ($dbHealth -eq "healthy" -and $redisHealth -eq "healthy") {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 2
}

if (-not $ready) {
    Write-Error "Database or Redis did not become healthy within 45 seconds."
    exit 1
}

Write-Host "[3/4] Running Alembic migrations and seeding knowledge base runbooks..."
& $VenvAlembic upgrade head
if ($LASTEXITCODE -ne 0) { exit 1 }

& $VenvPython -m scripts.seed_runbooks
if ($LASTEXITCODE -ne 0) { exit 1 }

$hasTelegramToken = $false
foreach ($line in Get-Content $EnvFile) {
    if ($line -match "^\s*TELEGRAM_BOT_TOKEN\s*=\s*(.+)$") {
        $val = $Matches[1].Trim().Trim('"').Trim("'")
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            $hasTelegramToken = $true
        }
    }
}

Write-Host "[4/4] Starting FastAPI, ARQ worker, and Telegram bot..."
$processes = @()
try {
    $apiProc = Start-Process -FilePath $VenvPython -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") -PassThru -NoNewWindow
    $processes += $apiProc

    $workerProc = Start-Process -FilePath $VenvArq -ArgumentList @("app.worker.tasks.WorkerSettings") -PassThru -NoNewWindow
    $processes += $workerProc

    if ($hasTelegramToken) {
        $botProc = Start-Process -FilePath $VenvPython -ArgumentList @("-m", "app.bot.main") -PassThru -NoNewWindow
        $processes += $botProc
    }
    else {
        Write-Host "[info] TELEGRAM_BOT_TOKEN is empty in .env - skipping Telegram bot polling."
    }

    Write-Host ""
    Write-Host "NightWatch is running:"
    Write-Host "  Web Console : http://127.0.0.1:8000"
    Write-Host "  API Docs    : http://127.0.0.1:8000/docs"
    Write-Host "  Press Ctrl+C to stop all processes."
    Write-Host ""

    while ($true) {
        foreach ($proc in $processes) {
            if ($proc.HasExited) {
                Write-Warning "Process PID $($proc.Id) exited with code $($proc.ExitCode)."
                return
            }
        }
        Start-Sleep -Seconds 1
    }
}
finally {
    Write-Host "`nStopping NightWatch processes..."
    foreach ($proc in $processes) {
        if ($null -ne $proc -and -not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
    }
}

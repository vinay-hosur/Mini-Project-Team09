$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Test-DockerReady {
    $ErrorActionPreference = 'Continue'
    $server = docker info --format '{{.OSType}}' 2>$null
    return $LASTEXITCODE -eq 0 -and $server -eq 'linux'
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Install Docker Desktop for Windows, then run Start-App.cmd again.'
    }

    if (-not (Test-DockerReady)) {
        $desktop = @(
            "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe"
            "$env:LOCALAPPDATA\Programs\DockerDesktop\Docker Desktop.exe"
        ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if ($desktop -and -not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
            Write-Host 'Starting Docker Desktop...'
            Start-Process -FilePath $desktop -WindowStyle Hidden
        }
        Write-Host 'Waiting for the Docker Linux engine...'
        $deadline = (Get-Date).AddMinutes(3)
        while (-not (Test-DockerReady)) {
            if ((Get-Date) -ge $deadline) {
                throw 'The Docker Linux engine did not start. Open Docker Desktop, complete any first-time setup, and select Linux containers.'
            }
            Start-Sleep -Seconds 2
        }
    }

    Write-Host 'Building the web app and starting the controller and five worker nodes...'
    docker compose up --build --detach
    if ($LASTEXITCODE -ne 0) {
        throw 'Docker Compose could not start CloudCluster. See the errors above.'
    }

    $appUrl = 'http://localhost:8000'
    $pending = @("$appUrl/api/health") + @(8001..8005 | ForEach-Object { "http://localhost:$_/health" })
    Write-Host 'Waiting for CloudCluster and its workers...'
    $deadline = (Get-Date).AddMinutes(2)
    while ($pending.Count -gt 0) {
        $pending = @($pending | Where-Object {
            try {
                $response = Invoke-WebRequest -Uri $_ -UseBasicParsing -TimeoutSec 2
                $response.StatusCode -ne 200
            } catch {
                $true
            }
        })
        if ($pending.Count -gt 0) {
            if ((Get-Date) -ge $deadline) {
                docker compose ps --all
                docker compose logs --tail 15
                throw "These services did not become ready: $($pending -join ', ')"
            }
            Start-Sleep -Seconds 2
        }
    }

    $page = Invoke-WebRequest -Uri $appUrl -UseBasicParsing -TimeoutSec 5
    if ($page.Headers['Content-Type'] -notmatch 'text/html') {
        throw 'The controller is running, but it is missing the built web app.'
    }
    Write-Host "CloudCluster is ready at $appUrl"
    Start-Process $appUrl
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}

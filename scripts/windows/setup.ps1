# R-CCS Bridge strawman: one-shot setup for Windows 11 (Arm64 or x64) with Docker Desktop (WSL2 backend).
# Run from the project folder:   powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path "$PSScriptRoot\..\..")

Write-Host "CPU architecture: $env:PROCESSOR_ARCHITECTURE" -ForegroundColor Cyan
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  throw "docker not found. Install Docker Desktop (Windows on Arm build) or Docker Engine inside WSL2, then re-run."
}
try { docker info --format "{{.OSType}}/{{.Architecture}}" | ForEach-Object { Write-Host "Docker engine: $_" -ForegroundColor Cyan } }
catch { throw "Docker is installed but the daemon is not running. Start Docker Desktop and re-run." }

if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env (heuristic mode, no keys needed)" }

docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

$port = 8080
(Get-Content .env | Where-Object { $_ -match '^BRIDGE_PORT=(\d+)' }) | ForEach-Object { $port = [int]($_ -replace 'BRIDGE_PORT=','') }
Write-Host "Waiting for the API on port $port ..."
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
  try { $r = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 3; if ($r.ok) { $ok = $true; break } } catch { Start-Sleep -Seconds 2 }
}
if (-not $ok) { docker compose logs --tail 60; throw "API did not become healthy" }
Write-Host ("Ready: {0} teams, {1} capability cards, {2} needs" -f $r.counts.teams, $r.counts.capabilities, $r.counts.needs) -ForegroundColor Green
Start-Process "http://127.0.0.1:$port/"

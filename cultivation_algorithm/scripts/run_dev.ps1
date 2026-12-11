param(
  [int]$Port = 19425,
  [string]$Host = "127.0.0.1",
  [switch]$Reload = $true
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $repoRoot

# ---- Optional: env vars for local dev ----
# NOTE: This script only sets them for the current PowerShell process.
# If you already set env vars elsewhere, these won't override unless you change them.
if (-not $env:WEATHER_PROVIDER) { $env:WEATHER_PROVIDER = "visualcrossing" }
# Fill your key here or set it in your shell before running:
#   $env:VISUAL_CROSSING_API_KEY = "YOUR_KEY"

# Cache is recommended for dev too (reduce repeated external calls)
if (-not $env:ENABLE_WEATHER_CACHE) { $env:ENABLE_WEATHER_CACHE = "1" }
if (-not $env:WEATHER_CACHE_TTL_S) { $env:WEATHER_CACHE_TTL_S = "1200" }

Write-Host "Repo: $repoRoot" -ForegroundColor DarkGray
Write-Host "Starting FastAPI dev server on http://${Host}:$Port" -ForegroundColor Green

$reloadFlag = ""
if ($Reload) { $reloadFlag = "--reload" }

python -m uvicorn main:app --host $Host --port $Port $reloadFlag

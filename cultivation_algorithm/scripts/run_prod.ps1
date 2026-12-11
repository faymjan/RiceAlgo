param(
  [int]$Port = 19425,
  [string]$Host = "0.0.0.0",
  [int]$Workers = 4
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $repoRoot

Write-Host "Repo: $repoRoot" -ForegroundColor DarkGray
Write-Host "Starting FastAPI (uvicorn) on http://${Host}:$Port with workers=$Workers" -ForegroundColor Green

python -m uvicorn main:app --host $Host --port $Port --workers $Workers

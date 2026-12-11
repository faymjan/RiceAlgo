param(
  [string]$VenvDir = ".venv_repro"
)

$ErrorActionPreference = "Stop"

Write-Host "Creating venv: $VenvDir" -ForegroundColor Cyan
python -m venv $VenvDir

Write-Host "Activating venv" -ForegroundColor Cyan
& "$VenvDir\Scripts\Activate.ps1"

Write-Host "Upgrading pip" -ForegroundColor Cyan
python -m pip install --upgrade pip

Write-Host "Installing (fully pinned) from requirements.lock.txt" -ForegroundColor Cyan
pip install -r requirements.lock.txt

Write-Host "Running tests" -ForegroundColor Cyan
pytest -q

Write-Host "Reproducible environment OK" -ForegroundColor Green


param(
  [string]$BaseUrl = "http://127.0.0.1:19425",
  [string]$ApiKey = "",
  [switch]$CheckAuth = $true,
  [switch]$CheckStrictWeather = $false,
  [string]$Lat = "",
  [string]$Lon = ""
)

$ErrorActionPreference = "Stop"

function _Assert($cond, [string]$msg) {
  if (-not $cond) { throw $msg }
}

Write-Host "[1/6] GET /v1/health" -ForegroundColor Cyan
$h = Invoke-RestMethod -Method Get -Uri "$BaseUrl/v1/health" -Headers @{}
$h | ConvertTo-Json -Depth 5 | Write-Host

Write-Host "[2/6] GET /openapi.json (check /v1 exists, legacy deprecated)" -ForegroundColor Cyan
$headers = @{}
if ($ApiKey) { $headers["X-API-Key"] = $ApiKey }
$spec = Invoke-RestMethod -Method Get -Uri "$BaseUrl/openapi.json" -Headers $headers

# legacy paths are present and deprecated
_Assert ($spec.paths."/v1/full-plan") "Missing /v1/full-plan from OpenAPI"
_Assert ($spec.paths."/v1/calculate") "Missing /v1/calculate from OpenAPI"
_Assert ($spec.paths."/full-plan".post.deprecated -eq $true) "Legacy /full-plan should be deprecated"
_Assert ($spec.paths."/calculate".post.deprecated -eq $true) "Legacy /calculate should be deprecated"

# /v1 operations should not be deprecated
_Assert ($spec.paths."/v1/full-plan".post.deprecated -ne $true) "/v1/full-plan should NOT be deprecated"
_Assert ($spec.paths."/v1/calculate".post.deprecated -ne $true) "/v1/calculate should NOT be deprecated"

Write-Host "OpenAPI ok" -ForegroundColor Green

Write-Host "[3/6] (optional) Auth checks" -ForegroundColor Cyan
if ($CheckAuth) {
  # If user provided ApiKey, validate that wrong key fails and good key works.
  if ($ApiKey) {
    $badHeaders = @{"X-API-Key" = "wrong-key"; "Content-Type"="application/json"}

    $payloadAuth = @{
      targetYield = 900
      plantingVariety = "南粳46"
      actualSowingDate = "2025-05-15"
      actualTransplantDate = "2025-06-15"
    } | ConvertTo-Json

    try {
      Invoke-WebRequest -Method Post -Uri "$BaseUrl/v1/full-plan" -Headers $badHeaders -Body $payloadAuth -UseBasicParsing | Out-Null
      throw "Expected 403 for wrong API key, but request succeeded"
    } catch {
      # Expected: 403
      if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
        _Assert ("$($_.Exception.Response.StatusCode)" -eq "Forbidden") "Expected 403 Forbidden for wrong API key"
      } else {
        throw
      }
    }

    Write-Host "Auth check (wrong key -> 403) ok" -ForegroundColor Green
  } else {
    Write-Host "(skip) ApiKey not provided; cannot validate 401/403 behavior from client side." -ForegroundColor Yellow
    Write-Host "Tip: rerun with -ApiKey <key> to validate auth." -ForegroundColor Yellow
  }
}

Write-Host "[4/6] POST /v1/full-plan" -ForegroundColor Cyan
$payload = @{
  targetYield = 900
  plantingVariety = "南粳46"
  actualSowingDate = "2025-05-15"
  actualTransplantDate = "2025-06-15"
} | ConvertTo-Json

try {
  $resp = Invoke-WebRequest -Method Post -Uri "$BaseUrl/v1/full-plan" -Headers ($headers + @{"Content-Type"="application/json"}) -Body $payload -UseBasicParsing
  Write-Host "Status: $($resp.StatusCode)" -ForegroundColor Green
  Write-Host "X-Request-Id: $($resp.Headers["X-Request-Id"])" -ForegroundColor Yellow
  _Assert ($resp.Headers["X-Request-Id"]) "Missing X-Request-Id header"
} catch {
  if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
    Write-Host "Request failed status: $($_.Exception.Response.StatusCode)" -ForegroundColor Red
  }
  throw
}

Write-Host "[5/6] GET /v1/metrics" -ForegroundColor Cyan
$m = Invoke-RestMethod -Method Get -Uri "$BaseUrl/v1/metrics" -Headers $headers
$m | ConvertTo-Json -Depth 5 | Write-Host

Write-Host "[6/6] (optional) strict_weather + VisualCrossing real fetch" -ForegroundColor Cyan
if ($CheckStrictWeather) {
  _Assert ($Lat -and $Lon) "-CheckStrictWeather requires -Lat and -Lon"

  $payloadSW = @{
    location = "custom"
    latitude = [double]$Lat
    longitude = [double]$Lon
    actualSowingDate = "2025-05-15"
    growthDays = 10
    options = @{ strict_weather = $true }
  } | ConvertTo-Json -Depth 6

  $resp2 = Invoke-WebRequest -Method Post -Uri "$BaseUrl/v1/full-plan" -Headers ($headers + @{"Content-Type"="application/json"}) -Body $payloadSW -UseBasicParsing
  Write-Host "Status: $($resp2.StatusCode)" -ForegroundColor Green

  try {
    $json2 = $resp2.Content | ConvertFrom-Json
    $digest = $json2.summary.weather_digest
    Write-Host ("weather_digest=" + ($digest | ConvertTo-Json -Depth 6)) -ForegroundColor Yellow
  } catch {
    Write-Host "Could not parse strict_weather response as JSON" -ForegroundColor Yellow
  }

  Write-Host "strict_weather check done (note: requires server configured with WEATHER_PROVIDER=visualcrossing and VISUAL_CROSSING_API_KEY)" -ForegroundColor Green
}

Write-Host "SMOKE TEST OK" -ForegroundColor Green

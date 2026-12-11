try {
  $r = Invoke-WebRequest -Uri "http://127.0.0.1:18255/" -UseBasicParsing -Headers @{"Cache-Control"="no-cache";"Pragma"="no-cache"}
  $html = $r.Content
  Write-Host "status" $r.StatusCode
  Write-Host "len" $html.Length
  Write-Host "has_progressArea" ($html -match 'id="progressArea"')
  Write-Host "has_progressMsg" ($html -match 'id="progressMsg"')
  Write-Host "has_progressDebug" ($html -match 'id="progressDebug"')
} catch {
  Write-Host "ERR" $_
}


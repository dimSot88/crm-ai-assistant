# Test the CRM Query API: start server, wait, call POST /query with curl, show result.
# Run from crm_chat_app folder: .\test_api.ps1

$Port = 8765
$Base = "http://127.0.0.1:$Port"
$BodyFile = Join-Path $PSScriptRoot "body.json"

# Start API in background job
$job = Start-Job -ScriptBlock {
    Set-Location $using:PSScriptRoot
    py -m uvicorn api:app --host 127.0.0.1 --port $using:Port
}

# Wait for server to be ready
$max = 15
for ($i = 0; $i -lt $max; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -Uri $Base -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($r.StatusCode -eq 200) { break }
    } catch {}
    if ($i -eq $max - 1) {
        Write-Host "Server did not start in time."
        Stop-Job $job; Remove-Job $job
        exit 1
    }
}

Write-Host "API is up at $Base"
Write-Host "Calling POST /query with body.json ..."
Write-Host ""

# Call API with curl
$result = curl.exe -s -X POST "$Base/query" -H "Content-Type: application/json" -d "@$BodyFile"
Write-Host $result

# Stop the server job
Stop-Job $job
Remove-Job $job
Write-Host ""
Write-Host "Done."

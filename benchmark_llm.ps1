# Benchmark OpenAI vs Ollama via /analyze endpoint.
# Run from crm_chat_app folder:
#   .\benchmark_llm.ps1

$Port = 8765
$Base = "http://127.0.0.1:$Port"
$OutDir = Join-Path $PSScriptRoot "benchmarks"
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$JsonOut = Join-Path $OutDir "benchmark_$Timestamp.json"
$CsvOut = Join-Path $OutDir "benchmark_$Timestamp.csv"

if (-not (Test-Path $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir | Out-Null
}

$providers = @(
    @{ provider = "openai"; model = "gpt-4o-mini" },
    @{ provider = "ollama"; model = "qwen2.5-coder:7b" }
)

$scenarios = @(
    @{
        prompt = "Build a targeting list of active White Caviar clients in Switzerland."
        expected_rules = @("targeting_sf_clients_join")
    },
    @{
        prompt = "What are distinct values of PRD_PGR_D_2 for skincare products?"
        expected_rules = @()
    },
    @{
        prompt = "Compute TRS for last month by store region."
        expected_rules = @("trs_flag")
    },
    @{
        prompt = "What is ACS for active clients in YTD?"
        expected_rules = @("acs_formula", "acs_denominator_distinct_clients")
    },
    @{
        prompt = "Count distinct clients by store hierarchy with grouping sets."
        expected_rules = @()
    }
)

Write-Host "Starting API server on $Base ..."
$job = Start-Job -ScriptBlock {
    Set-Location $using:PSScriptRoot
    py -m uvicorn api:app --host 127.0.0.1 --port $using:Port
}

try {
    $max = 20
    for ($i = 0; $i -lt $max; $i++) {
        Start-Sleep -Seconds 1
        try {
            $r = Invoke-WebRequest -Uri $Base -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($r.StatusCode -eq 200) { break }
        } catch {}
        if ($i -eq $max - 1) {
            throw "Server did not start in time."
        }
    }

    $results = @()
    foreach ($cfg in $providers) {
        foreach ($scenario in $scenarios) {
            $p = $scenario.prompt
            Write-Host "Running provider=$($cfg.provider), model=$($cfg.model)"
            $payload = @{
                text = $p
                provider = $cfg.provider
                model = $cfg.model
                benchmark = $true
            } | ConvertTo-Json -Depth 5

            try {
                $resp = Invoke-RestMethod -Uri "$Base/analyze" -Method Post -ContentType "application/json" -Body $payload -TimeoutSec 180
                $row = [PSCustomObject]@{
                    timestamp = (Get-Date).ToString("s")
                    provider = $cfg.provider
                    model = $cfg.model
                    prompt = $p
                    success = $true
                    runtime_seconds = $resp.benchmark.runtime_seconds
                    first_response_seconds = $resp.benchmark.first_response_seconds
                    tool_call_count = $resp.benchmark.tool_call_count
                    tool_error_count = $resp.benchmark.tool_error_count
                    validator_replans = $resp.benchmark.validator_replans
                    sql_extracted = $resp.benchmark.sql_extracted
                    status = $resp.benchmark.status
                    validation_action = $resp.validation.action
                    validation_passed = $resp.validation.passed
                    rule_checks_failed = (($resp.validation.rule_checks | Where-Object { -not $_.passed }) | Measure-Object).Count
                    expected_rules = ($scenario.expected_rules -join ";")
                    expected_rules_passed = $true
                }
                foreach ($rule in $scenario.expected_rules) {
                    $check = $resp.validation.rule_checks | Where-Object { $_.rule -eq $rule } | Select-Object -First 1
                    if (-not $check -or -not $check.passed) {
                        $row.expected_rules_passed = $false
                        break
                    }
                }
            } catch {
                $row = [PSCustomObject]@{
                    timestamp = (Get-Date).ToString("s")
                    provider = $cfg.provider
                    model = $cfg.model
                    prompt = $p
                    success = $false
                    runtime_seconds = $null
                    first_response_seconds = $null
                    tool_call_count = $null
                    tool_error_count = $null
                    validator_replans = $null
                    sql_extracted = $null
                    status = "error"
                    validation_action = $null
                    validation_passed = $false
                    rule_checks_failed = $null
                    expected_rules = ($scenario.expected_rules -join ";")
                    expected_rules_passed = $false
                    error = $_.Exception.Message
                }
            }
            $results += $row
        }
    }

    $results | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 $JsonOut
    $results | Export-Csv -NoTypeInformation -Encoding UTF8 $CsvOut

    Write-Host ""
    Write-Host "Benchmark complete."
    Write-Host "JSON: $JsonOut"
    Write-Host "CSV : $CsvOut"
}
finally {
    Stop-Job $job -ErrorAction SilentlyContinue
    Remove-Job $job -ErrorAction SilentlyContinue
}

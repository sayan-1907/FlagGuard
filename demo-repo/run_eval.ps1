param(
    [string]$BaseUrl = "http://127.0.0.1:8000",
    [string]$ConfigPath = "$PSScriptRoot\pr_urls.json",
    [string]$AdminToken = $env:FLAGGUARD_ADMIN_TOKEN
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ConfigPath)) {
    Write-Error "Config file not found: $ConfigPath`nCopy pr_urls.example.json to pr_urls.json and fill in real GitHub PR URLs."
    exit 1
}

$cases = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$headers = @{ "Content-Type" = "application/json" }
if ($AdminToken) {
    $headers["X-FlagGuard-Token"] = $AdminToken
}

$failures = 0
Write-Host ("{0,-26} {1,5} {2,8} {3,6} {4,-18} {5}" -f "CASE", "SCORE", "TIER", "FLAG", "STATUS", "RESULT")
Write-Host ("-" * 82)

foreach ($c in $cases) {
    $body = @{ pr_url = $c.pr_url } | ConvertTo-Json
    try {
        $resp = Invoke-RestMethod -Uri "$BaseUrl/api/analyze-pr?wait=true" -Method Post -Headers $headers -Body $body
    } catch {
        Write-Host ("{0,-26} {1}" -f $c.name, "ERROR: $($_.Exception.Message)") -ForegroundColor Red
        $failures++
        continue
    }

    $tierOk = $c.expected_tiers -contains $resp.risk_tier
    $flagOk = ($null -eq $c.expected_requires_flag) -or ($resp.requires_flag -eq $c.expected_requires_flag)
    $passed = $tierOk -and $flagOk

    if (-not $passed) { $failures++ }
    $resultLabel = if ($passed) { "PASS" } else { "FAIL" }
    $color = if ($passed) { "Green" } else { "Red" }

    Write-Host ("{0,-26} {1,5} {2,8} {3,6} {4,-18} {5}" -f $c.name, $resp.risk_score, $resp.risk_tier, $resp.requires_flag, $resp.status, $resultLabel) -ForegroundColor $color
}

Write-Host ("-" * 82)
if ($failures -gt 0) {
    Write-Error "$failures eval case(s) failed."
    exit 1
}
Write-Host "All eval cases passed!" -ForegroundColor Green


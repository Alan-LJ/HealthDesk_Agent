param(
    [double]$TemperatureC = 30.0,
    [double]$HumidityPercent = 25.0,
    [string]$AgentUrl = "http://127.0.0.1:8000"
)

$ErrorActionPreference = "Stop"
$observedAt = (Get-Date).ToUniversalTime().ToString("o")
$body = @{
    schema_version = "1.0"
    sensor_id = "demo-environment"
    sensor_kind = "environment"
    observed_at = $observedAt
    quality = "high"
    confidence = 0.98
    payload = @{
        source = "interview_demo"
        device_name = "Demo BLE ESS"
        temperature_c = $TemperatureC
        humidity_percent = $HumidityPercent
        signal_quality = "high"
        confidence = 0.98
        last_update_time = $observedAt
        diagnostic_allowed = $false
        medical_claim_allowed = $false
    }
} | ConvertTo-Json -Depth 5

$response = Invoke-RestMethod `
    -Uri "$AgentUrl/api/v1/ingestion/features" `
    -Method Post `
    -ContentType "application/json; charset=utf-8" `
    -Body $body

Write-Host "演示温湿度已推送：$TemperatureC °C / $HumidityPercent %RH" -ForegroundColor Green
$response | ConvertTo-Json -Depth 5

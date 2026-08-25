param(
    [string]$ApiBase = "http://127.0.0.1:8000",
    [ValidateRange(1, 240)]
    [int]$DurationMinutes = 20,
    [ValidateRange(5, 300)]
    [int]$SampleEverySeconds = 30,
    [ValidateRange(1, 120)]
    [int]$WindowMinutes = 15,
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"

if (-not $OutputPath) {
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $OutputPath = Join-Path "data\evaluation" "wellness-stage2-$stamp.csv"
}

$resolvedOutput = [System.IO.Path]::GetFullPath((Join-Path (Get-Location) $OutputPath))
$outputDirectory = Split-Path -Parent $resolvedOutput
New-Item -ItemType Directory -Force -Path $outputDirectory | Out-Null

$health = Invoke-RestMethod -Uri "$ApiBase/health"
if ($health.status -ne "ok") {
    throw "HealthDesk Agent 健康检查失败。"
}

$sampleCount = [Math]::Max(1, [Math]::Ceiling(($DurationMinutes * 60) / $SampleEverySeconds))
$rows = [System.Collections.Generic.List[object]]::new()

for ($sampleIndex = 0; $sampleIndex -lt $sampleCount; $sampleIndex++) {
    $forecast = Invoke-RestMethod -Uri "$ApiBase/api/v1/wellness/forecast/latest?minutes=$WindowMinutes"
    $row = [PSCustomObject]@{
        CapturedAt = (Get-Date).ToString("o")
        WindowEnd = $forecast.window_end
        ModelVersion = $forecast.model_version
        Musculoskeletal = $forecast.musculoskeletal.status
        Visual = $forecast.visual.status
        Thermal = $forecast.thermal.status
        Physiological = $forecast.physiological.status
        BreakPriority = $forecast.break_priority.status
        AlertEligible = $forecast.alert_eligible
        CooldownActive = $forecast.cooldown_active
        CooldownRemainingSec = $forecast.cooldown_remaining_sec
        InputQuality = $forecast.input_quality
        Coverage = $forecast.input_coverage_ratio
        Missing = ($forecast.missing_sensor_kinds -join ",")
        BreakExplanation = $forecast.break_priority.explanation
        UnknownReasons = ($forecast.break_priority.unknown_reasons -join ",")
    }
    $rows.Add($row)
    $row | Format-List
    $rows | Export-Csv -LiteralPath $resolvedOutput -NoTypeInformation -Encoding UTF8
    if ($sampleIndex -lt $sampleCount - 1) {
        Start-Sleep -Seconds $SampleEverySeconds
    }
}

Write-Host "评测记录已保存：$resolvedOutput"

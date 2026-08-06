param(
    [switch]$WithCollector
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonWindowlessPath = Join-Path $projectRoot ".venv\Scripts\pythonw.exe"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "未找到虚拟环境：$pythonPath。请先运行 scripts\setup_windows.ps1"
}

if ([string]::IsNullOrWhiteSpace($env:HEALTHDESK_AGENT_API)) {
    $env:HEALTHDESK_AGENT_API = "http://127.0.0.1:8000"
}
if ($WithCollector) {
    $env:ENABLE_PUSH_TO_AGENT = "true"
}

$server = Start-Process -FilePath $pythonPath `
    -ArgumentList "scripts\run_healthdesk_agent.py" `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -PassThru

Start-Sleep -Seconds 2

$pet = Start-Process -FilePath $pythonWindowlessPath `
    -ArgumentList "scripts\run_desktop_pet.py" `
    -WorkingDirectory $projectRoot `
    -PassThru

if ($WithCollector) {
    $collector = Start-Process -FilePath $pythonWindowlessPath `
        -ArgumentList "scripts\run_local_collector.py" `
        -WorkingDirectory $projectRoot `
        -PassThru
    Write-Host "Collector PID: $($collector.Id)"
}

Write-Host "HealthDesk Agent PID: $($server.Id)"
Write-Host "Desktop Pet PID: $($pet.Id)"
Write-Host "API 文档：http://127.0.0.1:8000/docs"

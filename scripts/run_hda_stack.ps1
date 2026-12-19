param(
    [switch]$WithCollector,
    [switch]$PetOnly
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pythonWindowlessPath = Join-Path $projectRoot ".venv\Scripts\pythonw.exe"

Write-Host "HealthDesk 目录：$projectRoot"
if ($WithCollector -and $PetOnly) {
    throw "-PetOnly 只启动桌宠，不能同时指定 -WithCollector。"
}
if (-not (Test-Path -LiteralPath $pythonPath) -or -not (Test-Path -LiteralPath $pythonWindowlessPath)) {
    throw "未找到虚拟环境：$pythonPath。请先运行 scripts\setup_windows.ps1"
}

# The desktop pet uses the same per-session lock in all checkouts.
$mutex = $null
if ([System.Threading.Mutex]::TryOpenExisting('Local\HealthDeskAgent-XiaoLing-DesktopPet', [ref]$mutex)) {
    $mutex.Dispose()
    throw "当前已有桌宠在运行。若要换版本，请右键旧桌宠选择「退出」，再从此目录运行 .\scripts\run_hda_stack.bat -PetOnly。"
}

$port = if ($env:HDA_PORT) { [int]$env:HDA_PORT } else { 8000 }
$localApi = "http://127.0.0.1:$port"
if ([string]::IsNullOrWhiteSpace($env:HEALTHDESK_AGENT_API)) {
    $env:HEALTHDESK_AGENT_API = $localApi
}

function Test-HealthDeskAgent {
    try {
        $info = Invoke-RestMethod -Uri "$localApi/" -TimeoutSec 2
        return ($info.name -eq "HealthDesk Agent")
    } catch {
        return $false
    }
}

if ($PetOnly) {
    Write-Host "仅启动桌宠，保持现有 Agent 和采集器不变。"
} else {
    if ($WithCollector) {
        $env:ENABLE_PUSH_TO_AGENT = "true"
    }
    if (Test-HealthDeskAgent) {
        Write-Host "复用 $localApi 上已有的 HealthDesk Agent。"
    } else {
        $server = Start-Process -FilePath $pythonPath -ArgumentList 'scripts\run_healthdesk_agent.py' `
            -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
        $deadline = [DateTime]::UtcNow.AddSeconds(45)
        while (-not (Test-HealthDeskAgent)) {
            if ($server.HasExited -or [DateTime]::UtcNow -ge $deadline) {
                throw "HealthDesk Agent 未就绪，请检查本机端口 $port 和服务启动日志。"
            }
            Start-Sleep -Milliseconds 350
        }
        Write-Host "HealthDesk Agent 已就绪：$localApi"
    }
    Write-Host "API 文档：$localApi/docs"
}

# A venv launcher's PID can differ from the process actually hosting Tk.
$report = Join-Path ([IO.Path]::GetTempPath()) ("hda-pet-" + [Guid]::NewGuid().ToString('N') + ".json")
$petArgs = @('scripts\run_desktop_pet.py', '--startup-report', ('"' + $report + '"'))
if ($PetOnly) { $petArgs += '--show-pet' }

try {
    $pet = Start-Process -FilePath $pythonWindowlessPath -ArgumentList $petArgs `
        -WorkingDirectory $projectRoot -PassThru
    if ($WithCollector) {
        $collector = Start-Process -FilePath $pythonWindowlessPath -ArgumentList 'scripts\run_local_collector.py' `
            -WorkingDirectory $projectRoot -PassThru
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    do {
        if ($pet.HasExited) {
            throw "桌宠在菜单就绪前退出。请检查是否已有旧版本运行，或在此目录使用 .\.venv\Scripts\python.exe .\scripts\run_desktop_pet.py 查看错误。"
        }
        if ([DateTime]::UtcNow -ge $deadline) {
            throw "尚未收到桌宠菜单就绪信息。请检查桌宠窗口或已有实例的提示。"
        }
        Start-Sleep -Milliseconds 200
        $ready = $null
        if (Test-Path -LiteralPath $report) {
            try {
                $ready = Get-Content -LiteralPath $report -Raw -Encoding UTF8 | ConvertFrom-Json
            } catch {
                # The child may still be writing its short report.
            }
        }
    } until ($ready)
    if ($ready.project -ne $projectRoot -or $ready.menu -ne '切换形象' -or !$ready.characters) {
        throw "桌宠加载目录或菜单与预期不符。实际目录：$($ready.project)"
    }
    Write-Host "Desktop Pet PID: $($ready.pid)"
    Write-Host "右键桌宠 → $($ready.menu)（$($ready.characters.Count) 款）"
    Write-Host ($ready.characters -join ' / ')
    if ($WithCollector) {
        if ($collector.HasExited) {
            if ($collector.ExitCode -ne 0) { throw "采集器启动失败，退出码 $($collector.ExitCode)。" }
            Write-Host "已请求唤醒已有采集器。"
        } else {
            Write-Host "已请求启动采集器。"
        }
    }
} finally {
    if (Test-Path -LiteralPath $report) { Remove-Item -LiteralPath $report -Force }
}

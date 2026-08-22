$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$requirements = Join-Path $projectRoot "requirements-vision.txt"
$modelDir = Join-Path $projectRoot "healthdesk_agent\models"
$modelPath = Join-Path $modelDir "pose_landmarker_lite.task"
$modelUrl = "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/latest/pose_landmarker_lite.task"

if (-not (Test-Path -LiteralPath $venvPython)) {
    throw "未找到项目虚拟环境，请先运行 scripts\setup_windows.ps1。"
}

& $venvPython -m pip install -r $requirements
if ($LASTEXITCODE -ne 0) {
    throw "坐姿评估依赖安装失败。"
}

New-Item -ItemType Directory -Path $modelDir -Force | Out-Null
if (-not (Test-Path -LiteralPath $modelPath) -or (Get-Item -LiteralPath $modelPath).Length -lt 1000000) {
    $temporaryPath = "$modelPath.download"
    Invoke-WebRequest -Uri $modelUrl -OutFile $temporaryPath
    if ((Get-Item -LiteralPath $temporaryPath).Length -lt 1000000) {
        Remove-Item -LiteralPath $temporaryPath -Force
        throw "Pose Landmarker 模型下载不完整。"
    }
    Move-Item -LiteralPath $temporaryPath -Destination $modelPath -Force
}

Write-Host "坐姿评估依赖与 Pose Landmarker 模型已安装。" -ForegroundColor Green
Write-Host "打开 HealthDesk Local Data Collector，在 BLE 数据采集页点击“启动坐姿评估”。"

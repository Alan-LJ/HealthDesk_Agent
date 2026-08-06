$ErrorActionPreference = "Stop"

Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    py -3.12 -m venv .venv
}

$python = ".venv\Scripts\python.exe"

& $python -m pip install `
    "beautifulsoup4>=4.12,<5" `
    "fastembed>=0.7,<1" `
    "lxml>=5,<7" `
    "pymupdf4llm>=0.2.9,<1" `
    "pyclipper>=1.2" `
    "Shapely>=1.7.1"

& $python -c "import cv2" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $python -m pip install "opencv-python>=4.10,<5"
}

# PositionDetect may already provide opencv-contrib-python. Installing RapidOCR
# without dependency resolution avoids replacing the in-use cv2 binary.
& $python -m pip install --no-deps "rapidocr-onnxruntime>=1.4,<2"

Write-Host "RAG 依赖安装完成。下一步：$python .\scripts\build_knowledge_base.py" -ForegroundColor Green

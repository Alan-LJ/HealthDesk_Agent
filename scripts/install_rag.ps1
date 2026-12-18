$ErrorActionPreference = "Stop"

Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    py -3.12 -m venv .venv
}

$python = ".venv\Scripts\python.exe"

$requirements = "requirements-rag.txt"
$hasCv2 = & $python -c "from importlib.util import find_spec; print(int(find_spec('cv2') is not None))"
if ($LASTEXITCODE -ne 0) { throw "Could not check OpenCV availability." }

if ($hasCv2 -eq "1") {
    # MediaPipe provides cv2 via opencv-contrib-python. A second wheel overwrites it.
    $packages = Get-Content -LiteralPath $requirements -Encoding UTF8 |
        ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("#") }
    $ocr = $packages | Where-Object { $_ -match '^rapidocr-onnxruntime\b' }
    $other = $packages | Where-Object { $_ -notmatch '^(opencv-python|rapidocr-onnxruntime)\b' }
    # Supply RapidOCR's non-OpenCV dependencies before bypassing its resolver.
    & $python -m pip install $other "pyclipper>=1.2" "Shapely>=1.7.1,!=2.0.4" `
        "six>=1.15" "PyYAML" "Pillow" "onnxruntime>=1.7" "tqdm" "numpy>=1.26,<3"
    if ($LASTEXITCODE -ne 0) { throw "Could not install RAG dependencies." }
    & $python -m pip install --no-deps $ocr
} else {
    & $python -m pip install -r $requirements
}
if ($LASTEXITCODE -ne 0) { throw "Could not install the RAG packages." }
& $python -c "import cv2, pymupdf, pymupdf4llm, rapidocr_onnxruntime"
if ($LASTEXITCODE -ne 0) { throw "RAG dependency import check failed." }

Write-Host "RAG 依赖安装完成。下一步：$python .\scripts\build_knowledge_base.py" -ForegroundColor Green

param([int]$Port = 8775, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$projectDir = $PSScriptRoot
Set-Location -LiteralPath $projectDir
$projectPython = Join-Path $projectDir '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) {
    Write-Host '首次启动：正在建立 Python 环境……'
    $knownPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    if (Test-Path -LiteralPath $knownPython) {
        & $knownPython -m venv (Join-Path $projectDir '.venv')
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv (Join-Path $projectDir '.venv')
    } else {
        & python -m venv (Join-Path $projectDir '.venv')
    }
    if ($LASTEXITCODE -ne 0) { throw '请先安装 Python 3.11 或更新版本。' }
}
& $projectPython -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('bs4') else 1)"
if ($LASTEXITCODE -ne 0) {
    & $projectPython -m pip install -r (Join-Path $projectDir 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，请检查网络后重试。' }
}
$appUrl = "http://127.0.0.1:$Port"
try {
    $existing = Invoke-RestMethod -Uri "$appUrl/api/health" -TimeoutSec 2
    if ($existing.status -eq 'ok' -and $existing.application -eq 'StockReview') {
        if (-not $NoBrowser) { Start-Process $appUrl }
        Write-Host "StockReview 已在运行：$appUrl"
        exit 0
    }
} catch { }
$env:PYTHONIOENCODING = 'utf-8'
$arguments = @((Join-Path $projectDir 'run.py'), '--port', $Port)
if (-not $NoBrowser) { $arguments += '--open' }
Write-Host "StockReview：$appUrl"
Write-Host '保持此窗口开启即可使用；Ctrl+C 停止服务。记录保存在本机；已授权的建议生成会经本机 Codex 向 OpenAI 发送本次输入、相关行情和少量历史摘录。'
& $projectPython @arguments

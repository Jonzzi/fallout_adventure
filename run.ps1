# Запуск Fallout Adventure для Windows: .venv (Python 3.11) -> pip install -> preflight -> main.py.
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"

function Test-Python311 {
    param([string]$Command, [string[]]$Prefix = @())
    try {
        $output = & $Command @Prefix -c "import sys; print('ok' if sys.version_info[:2] == (3, 11) else 'bad')" 2>$null
        return ($LASTEXITCODE -eq 0 -and ($output -join "`n").Trim() -eq "ok")
    } catch {
        return $false
    }
}

if (-not (Test-Path $VenvPython)) {
    $base = $null
    $baseArgs = @()
    if ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-Python311 "py" @("-3.11"))) {
        $base = "py"
        $baseArgs = @("-3.11")
    } elseif ((Get-Command python3.11 -ErrorAction SilentlyContinue) -and (Test-Python311 "python3.11")) {
        $base = "python3.11"
    } elseif ((Get-Command python -ErrorAction SilentlyContinue) -and (Test-Python311 "python")) {
        $base = "python"
    }
    if (-not $base) {
        Write-Error "Нужен Python 3.11. Установи его с python.org (галочка Add python.exe to PATH) или через py -3.11."
        exit 2
    }
    Write-Host "Создаю .venv через $base ..."
    & $base @baseArgs -m venv (Join-Path $Root ".venv")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) {
        Write-Error "Не удалось создать .venv. Проверь установку Python 3.11 и модуля venv."
        exit 2
    }
}

$marker = Join-Path $Root ".venv\.requirements-installed"
$requirements = Join-Path $Root "requirements.txt"
$needInstall = -not (Test-Path $marker)
if (-not $needInstall) {
    $needInstall = (Get-Item $requirements).LastWriteTimeUtc -gt (Get-Item $marker).LastWriteTimeUtc
}
if ($needInstall) {
    Write-Host "Устанавливаю зависимости из requirements.txt ..."
    & $VenvPython -m pip install --disable-pip-version-check -r $requirements
    if ($LASTEXITCODE -ne 0) {
        Write-Error "pip install -r requirements.txt завершился с ошибкой."
        exit 2
    }
    Set-Content -Path $marker -Value (Get-Date).ToUniversalTime().ToString("o") -Encoding ascii
}

$preflightArgs = @()
foreach ($arg in $args) {
    if ($arg -eq "--no-llm") {
        $preflightArgs += "--skip-llm"
    }
}
& $VenvPython (Join-Path $Root "tools\preflight.py") @preflightArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
& $VenvPython (Join-Path $Root "main.py") @args
exit $LASTEXITCODE

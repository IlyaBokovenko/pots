# Сборка инсталлятора: pwsh installer/build.ps1
# Нужны Python 3.12+ и Inno Setup 6.3+ или 7 (jrsoftware.org).
# Версия берётся из pots_update.py.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

function Invoke-Step([scriptblock]$Step) {
    & $Step
    if ($LASTEXITCODE) { throw "Ошибка ($LASTEXITCODE): $Step" }
}

$Version = [regex]::Match((Get-Content -Raw pots_update.py), 'VERSION = "([\d.]+)"').Groups[1].Value
if (-not $Version) { throw 'Не найдена версия в pots_update.py.' }

$iscc = @(
    (Get-Command iscc -ErrorAction Ignore).Source
    foreach ($n in 7, 6) {
        "$env:LOCALAPPDATA\Programs\Inno Setup $n\ISCC.exe"
        "$env:ProgramFiles\Inno Setup $n\ISCC.exe"
        "${env:ProgramFiles(x86)}\Inno Setup $n\ISCC.exe"
    }
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) { throw 'Не найден Inno Setup (ISCC.exe).' }

$py = '.venv-build\Scripts\python.exe'
if (-not (Test-Path $py)) { Invoke-Step { python -m venv .venv-build } }
Invoke-Step { & $py -m pip install -q -r requirements.txt pyinstaller pytest }
Invoke-Step { & $py -m pytest -q }
Invoke-Step { & $py installer\make_icon.py }
Invoke-Step { & $py -m PyInstaller --noconfirm --log-level WARN --windowed `
    --name Pots --icon "$PWD\installer\pots.ico" --specpath build pots.py }
Invoke-Step { & $iscc /Qp "/DAppVersion=$Version" installer\pots.iss }
Get-Item "dist\Pots-Setup-$Version.exe" | Select-Object FullName, Length

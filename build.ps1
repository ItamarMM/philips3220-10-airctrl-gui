$ErrorActionPreference = 'Stop'

$AppDir = $PSScriptRoot
$RootDir = Split-Path -Parent $AppDir
$Python = Join-Path $AppDir '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) {
    $Python = Join-Path $RootDir '.venv\Scripts\python.exe'
}
$Requirements = Join-Path $AppDir 'requirements.txt'
$Icon = Join-Path $AppDir 'assets\philips3220-10-airctrl-gui.ico'
$IconPng = Join-Path $AppDir 'assets\philips3220-10-airctrl-gui.png'
$IconAssets = Join-Path $AppDir 'assets\icons'
$FlagAssets = Join-Path $AppDir 'assets\flags'
$ExecutableName = 'philips3220-10-airctrl-gui'
$Dist = Join-Path $AppDir 'dist'
$Work = Join-Path $AppDir 'build'
$Translations = Join-Path $AppDir 'assets\translations'

foreach ($OutputDirectory in @($Work, $Dist)) {
    if (Test-Path -LiteralPath $OutputDirectory) {
        Remove-Item -LiteralPath $OutputDirectory -Recurse -Force
    }
}

if (-not (Test-Path $Python)) {
    throw "No se encontró el Python del entorno aislado: $Python"
}

& $Python -m pip install -r $Requirements
if ($LASTEXITCODE -ne 0) {
    throw 'No se pudieron instalar las dependencias de interfaz y empaquetado.'
}

& $Python (Join-Path $AppDir 'main.py') --make-icon $Icon
if ($LASTEXITCODE -ne 0) {
    throw 'No se pudo generar el icono del ejecutable.'
}

New-Item -ItemType Directory -Force -Path $Work | Out-Null

& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name $ExecutableName `
    --icon $Icon `
    --collect-all customtkinter `
    --collect-all aiocoap `
    --add-data "$IconPng;assets" `
    --add-data "$IconAssets;assets/icons" `
    --add-data "$FlagAssets;assets/flags" `
    --add-data "$Translations;assets/translations" `
    --distpath $Dist `
    --workpath $Work `
    --specpath $Work `
    (Join-Path $AppDir 'main.py')
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller no pudo crear $ExecutableName.exe."
}

Write-Host "Ejecutable creado: $(Join-Path $Dist "$ExecutableName.exe")"

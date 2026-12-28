<#
.SYNOPSIS
    Compila el ejecutable Windows (--onedir) de E.D.E.N. / EVA usando PyInstaller.
.DESCRIPTION
    Limpia compilaciones previas, genera dist\EDEN\EDEN.exe y prepara las carpetas
    externas models\ y data\ junto al ejecutable para operación 100 % offline.
#>

$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

Write-Host "=== E.D.E.N. / EVA - Compilación Windows (.exe) ===" -ForegroundColor Green
Write-Host "Directorio del proyecto: $ProjectRoot"

if (Test-Path "build") {
    Remove-Item -Recurse -Force "build"
}
if (Test-Path "dist\EDEN") {
    Remove-Item -Recurse -Force "dist\EDEN"
}

Write-Host "Verificando PyInstaller..."
python -m PyInstaller --version

Write-Host "Ejecutando PyInstaller con build_exe.spec..."
python -m PyInstaller --clean --noconfirm build_exe.spec

$DistDir = Join-Path $ProjectRoot "dist\EDEN"
if (-not (Test-Path (Join-Path $DistDir "EDEN.exe"))) {
    throw "No se generó dist\EDEN\EDEN.exe."
}

# Carpetas externas junto al .exe (APP_ROOT en backend/core/config.py)
$ExternalDirs = @(
    "models\llm",
    "models\stt",
    "models\tts",
    "data\exports\charts"
)

foreach ($rel in $ExternalDirs) {
    $target = Join-Path $DistDir $rel
    New-Item -ItemType Directory -Force -Path $target | Out-Null
}

Write-Host ""
Write-Host "Compilación completada correctamente." -ForegroundColor Green
Write-Host "Ejecutable: $DistDir\EDEN.exe"
Write-Host "Coloque los modelos offline en:"
Write-Host "  - $DistDir\models\llm\"
Write-Host "  - $DistDir\models\stt\"
Write-Host "  - $DistDir\models\tts\"

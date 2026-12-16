[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BuildDirectory = Join-Path $Root "build\native-title\windows-x64-release"
$OutputDirectory = Join-Path $Root "native\bin"
$RuntimeDirectory = Join-Path (Split-Path -Parent $Root) "resources\native"
$Dll = Join-Path $BuildDirectory "bin\Release\cutdeck_text_renderer.dll"

if (-not (Get-Command cmake -ErrorAction SilentlyContinue)) {
    throw "CMake 3.25 ou plus récent est requis."
}

Push-Location $Root
try {
    cmake --preset windows-x64-release
    if ($LASTEXITCODE -ne 0) { throw "La configuration CMake a échoué." }
    cmake --build --preset windows-x64-release --parallel
    if ($LASTEXITCODE -ne 0) { throw "La compilation C++ a échoué." }
    ctest --test-dir $BuildDirectory -C Release --output-on-failure
    if ($LASTEXITCODE -ne 0) { throw "La validation native a échoué." }
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath $Dll)) {
    throw "La DLL attendue n'a pas été produite : $Dll"
}

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
New-Item -ItemType Directory -Force -Path $RuntimeDirectory | Out-Null
Copy-Item -LiteralPath $Dll -Destination $OutputDirectory -Force
Copy-Item -LiteralPath $Dll -Destination $RuntimeDirectory -Force
Write-Host "Moteur de titres ABI 1 compilé : $OutputDirectory\cutdeck_text_renderer.dll"

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$RuntimePointer = Join-Path $Root "cuvio-runtime.txt"
$PythonW = $null

if (Test-Path -LiteralPath $RuntimePointer) {
    $PythonW = [string](Get-Content -LiteralPath $RuntimePointer -Raw)
    $PythonW = $PythonW.Trim()
}

if ([string]::IsNullOrWhiteSpace($PythonW) -or -not (Test-Path -LiteralPath $PythonW)) {
    $LocalPythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
    if (Test-Path -LiteralPath $LocalPythonW) {
        $PythonW = $LocalPythonW
    }
}

if ([string]::IsNullOrWhiteSpace($PythonW) -or -not (Test-Path -LiteralPath $PythonW)) {
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show(
        "Cuvio n'est pas encore installe. Lancez d'abord INSTALLER_CUVIO.ps1.",
        "Cuvio",
        "OK",
        "Information"
    ) | Out-Null
    exit 1
}

Start-Process -FilePath $PythonW -ArgumentList "run_cuvio.py" -WorkingDirectory $Root

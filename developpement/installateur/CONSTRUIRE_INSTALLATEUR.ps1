# Cuvio - fabrique Cuvio-Setup-<version>.exe (installateur Windows classique).
# A lancer une fois sur un PC Windows 64 bits connecte a Internet (CONSTRUIRE_INSTALLATEUR.bat).
# Resultat : build\sortie\Cuvio-Setup-<version>.exe (+ empreinte SHA256).
# Option -AvecCles : garde resources\default_keys.json (cles personnelles). NE PAS publier ce build.
param([switch]$AvecCles, [string]$PythonVersion = "3.12.10")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
$Build = Join-Path $Root "build"
$Payload = Join-Path $Build "payload"
$Cache = Join-Path $Build "telechargements"
$Out = Join-Path $Build "sortie"
$Log = Join-Path $Root "cuvio-build.log"
Set-Content -LiteralPath $Log -Value "Cuvio - journal de fabrication de l'installateur" -Encoding UTF8

function Say([string]$m) { Write-Host $m; Add-Content -LiteralPath $Log -Value $m -Encoding UTF8 }
function Run([string]$exe, [string[]]$arguments) {
    Say ("> {0} {1}" -f $exe, ($arguments -join " "))
    & $exe @arguments 2>&1 | ForEach-Object { Add-Content -LiteralPath $Log -Value "$_" -Encoding UTF8 }
    if ($LASTEXITCODE -ne 0) { throw ("Echec ({0}) : {1}" -f $LASTEXITCODE, $exe) }
}
function Download([string]$url, [string]$dest) {
    if (Test-Path -LiteralPath $dest) { Say "Deja telecharge : $dest"; return }
    Say "Telechargement : $url"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $dest
}

try {
    $version = (Select-String -Path (Join-Path $Root "src\cuvio\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
    Say "Cuvio $version"
    New-Item -ItemType Directory -Force -Path $Cache, $Out | Out-Null
    if (Test-Path -LiteralPath $Payload) { Remove-Item -LiteralPath $Payload -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $Payload | Out-Null

    # 1) Python integre (version "embeddable", sans installation)
    $runtime = Join-Path $Payload "runtime"
    $pyZip = Join-Path $Cache "python-$PythonVersion-embed-amd64.zip"
    Download "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" $pyZip
    Expand-Archive -LiteralPath $pyZip -DestinationPath $runtime -Force
    $pth = Get-ChildItem -LiteralPath $runtime -Filter "python3*._pth" | Select-Object -First 1
    $zipName = [IO.Path]::GetFileNameWithoutExtension($pth.Name).Replace("_pth", "")
    Set-Content -LiteralPath $pth.FullName -Encoding ASCII -Value @("$zipName.zip", ".", "../src", "Lib/site-packages", "import site")
    $py = Join-Path $runtime "python.exe"

    # 2) pip puis les bibliotheques de Cuvio
    $getPip = Join-Path $Cache "get-pip.py"
    Download "https://bootstrap.pypa.io/get-pip.py" $getPip
    Run $py @($getPip, "--no-warn-script-location", "--disable-pip-version-check")
    Run $py @("-m", "pip", "install", "--no-warn-script-location", "--disable-pip-version-check", "-r", (Join-Path $Root "requirements.txt"))
    Run $py @("-m", "pip", "install", "--no-warn-script-location", "--disable-pip-version-check", "--no-deps", "--force-reinstall", "onnxruntime-directml==1.24.4")
    Run $py @("-c", "import PySide6, cv2, faster_whisper, onnxruntime as o; print('DmlExecutionProvider' in o.get_available_providers())")

    # 3) FFmpeg integre (build GPL de BtbN, branche STABLE 8.1 - jamais 'master', qui change sans prevenir ; avec x264 ; licence GPL, voir aide\LICENCES-TIERCES.txt)
    $ffZip = Join-Path $Cache "ffmpeg-n8.1-win64-gpl.zip"
    Download "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-8.1.zip" $ffZip
    $ffTmp = Join-Path $Cache "ffmpeg"
    if (Test-Path -LiteralPath $ffTmp) { Remove-Item -LiteralPath $ffTmp -Recurse -Force }
    Expand-Archive -LiteralPath $ffZip -DestinationPath $ffTmp -Force
    $tools = Join-Path $Payload "tools"
    New-Item -ItemType Directory -Force -Path $tools | Out-Null
    foreach ($n in @("ffmpeg.exe", "ffprobe.exe")) {
        $f = Get-ChildItem -LiteralPath $ffTmp -Recurse -Filter $n | Select-Object -First 1
        if ($null -eq $f) { throw "$n introuvable dans l'archive FFmpeg." }
        Copy-Item -LiteralPath $f.FullName -Destination $tools
    }
    Run (Join-Path $tools "ffmpeg.exe") @("-version")
    # V1.6.0 : empreinte du FFmpeg livre (la mise a jour ne le retelecharge que s'il change)
    $ffStamp = (& (Join-Path $tools "ffmpeg.exe") -hide_banner -version | Select-Object -First 1).Trim()
    Set-Content -LiteralPath (Join-Path $tools "ffmpeg-stamp.txt") -Value $ffStamp -Encoding ASCII

    # 4) Cuvio lui-meme
    foreach ($d in @("src", "resources", "exemples", "aide")) {
        Copy-Item -LiteralPath (Join-Path $Root $d) -Destination $Payload -Recurse -Force
    }
    foreach ($f in @("run_cuvio.py", "requirements.txt", "README.md")) {
        if (Test-Path -LiteralPath (Join-Path $Root $f)) { Copy-Item -LiteralPath (Join-Path $Root $f) -Destination $Payload }
    }
    Copy-Item -LiteralPath (Join-Path $Root "developpement\installateur\Cuvio.exe") -Destination $Payload
    if (-not $AvecCles) {
        $k = Join-Path $Payload "resources\default_keys.json"
        if (Test-Path -LiteralPath $k) { Remove-Item -LiteralPath $k -Force }
        Say "Cles personnelles retirees de l'installateur (build public)."
    } else {
        Say "ATTENTION : build AVEC vos cles personnelles. Ne le publiez pas."
    }
    Get-ChildItem -LiteralPath $Payload -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
    # V1.9.0 : code deja compile, verifie par empreinte (valable apres copie ou
    # decompression). Avant : le premier lancement compilait Cuvio et toutes ses
    # bibliotheques (plusieurs secondes de plus, antivirus compris).
    Say "Compilation du code Python (.pyc)..."
    & $py -m compileall -q -j 0 --invalidation-mode checked-hash (Join-Path $Payload "src") (Join-Path $runtime "Lib") 2>&1 | Out-Null
    $global:LASTEXITCODE = 0

    # 4b) V1.1.0 : empreinte du moteur + paquet de mise a jour leger (code seul)
    $reqHash = (Get-FileHash -LiteralPath (Join-Path $Root "requirements.txt") -Algorithm SHA256).Hash.ToLower()
    $stamp = "py$PythonVersion-dml1.24.4-$reqHash"
    Set-Content -LiteralPath (Join-Path $Payload "runtime-stamp.txt") -Value $stamp -Encoding ASCII
    $manifest = @{ version = $version; runtime_stamp = $stamp; ffmpeg_stamp = $ffStamp } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $Payload "manifest.json"), $manifest, (New-Object Text.UTF8Encoding($false)))
    $pack = Join-Path $Build "paquet"
    if (Test-Path -LiteralPath $pack) { Remove-Item -LiteralPath $pack -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $pack | Out-Null
    foreach ($e in @("src", "resources", "aide", "exemples", "run_cuvio.py", "requirements.txt", "README.md", "Cuvio.exe", "manifest.json")) {
        $src = Join-Path $Payload $e
        if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination $pack -Recurse -Force }
    }
    $updateZip = Join-Path $Out "Cuvio-Update-$version.zip"
    if (Test-Path -LiteralPath $updateZip) { Remove-Item -LiteralPath $updateZip -Force }
    # Compress-Archive ecrit des antislash dans les noms : on utilise .NET avec des "/".
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::Open($updateZip, "Create")
    try {
        Get-ChildItem -LiteralPath $pack -Recurse -File | ForEach-Object {
            $rel = $_.FullName.Substring($pack.Length + 1).Replace([string][char]92, "/")
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $_.FullName, $rel, [IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $zip.Dispose() }
    $zh = (Get-FileHash -LiteralPath $updateZip -Algorithm SHA256).Hash.ToLower()
    Set-Content -LiteralPath "$updateZip.sha256" -Value "$zh  Cuvio-Update-$version.zip" -Encoding ASCII
    Say "Paquet de mise a jour : $updateZip"

    # V1.6.0 : paquet FFmpeg separe (seulement quand FFmpeg change)
    $ffPack = Join-Path $Out "Cuvio-FFmpeg-$version.zip"
    if (Test-Path -LiteralPath $ffPack) { Remove-Item -LiteralPath $ffPack -Force }
    $zip = [IO.Compression.ZipFile]::Open($ffPack, "Create")
    try {
        foreach ($n in @("ffmpeg.exe", "ffprobe.exe", "ffmpeg-stamp.txt")) {
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, (Join-Path $tools $n), "tools/$n", [IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $zip.Dispose() }
    $fh = (Get-FileHash -LiteralPath $ffPack -Algorithm SHA256).Hash.ToLower()
    Set-Content -LiteralPath "$ffPack.sha256" -Value "$fh  Cuvio-FFmpeg-$version.zip" -Encoding ASCII
    Say "Paquet FFmpeg : $ffPack"

    # 5) Inno Setup
    $iscc = @(
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ($null -eq $iscc) {
        Say "Inno Setup absent : installation avec winget (sans droits administrateur)..."
        $w = Get-Command "winget.exe" -ErrorAction SilentlyContinue
        if ($null -eq $w) { throw "Inno Setup est absent et winget est indisponible. Installez Inno Setup 6 (jrsoftware.org) puis relancez." }
        & $w.Source install --id JRSoftware.InnoSetup -e --scope user --accept-package-agreements --accept-source-agreements 2>&1 | ForEach-Object { Add-Content -LiteralPath $Log -Value "$_" -Encoding UTF8 }
        $iscc = @(
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
            "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
            "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
        ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if ($null -eq $iscc) { throw "Inno Setup n'a pas pu etre installe." }
    }
    Run $iscc @("/Qp", "/DVersion=$version", "/DPayload=$Payload", "/DOutDir=$Out", (Join-Path $Root "developpement\installateur\cuvio.iss"))

    $exe = Join-Path $Out "Cuvio-Setup-$version.exe"
    if (-not (Test-Path -LiteralPath $exe)) { throw "L'installateur n'a pas ete produit." }
    $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
    Set-Content -LiteralPath "$exe.sha256" -Value "$hash  Cuvio-Setup-$version.exe" -Encoding ASCII
    $mo = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB)
    Say ""
    Say "Installateur pret ($mo Mo) : $exe"
    Say "SHA256 : $hash"
    exit 0
}
catch {
    Say ("ERREUR : {0}" -f $_.Exception.Message)
    Write-Host "La fabrication a echoue. Envoyez le fichier : $Log" -ForegroundColor Red
    exit 1
}

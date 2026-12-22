[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = $PSScriptRoot
$LogPath = Join-Path $Root "cuvio-install.log"
# Reprise de CutDeck (ancien nom) : les donnees (sons, modeles, styles) passent dans
# le dossier Cuvio. Le moteur Python partage (Runtime) reste ou il est : un
# environnement virtuel ne se deplace pas.
if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    $LegacyData = Join-Path $env:LOCALAPPDATA "CutDeck"
    $NewData = Join-Path $env:LOCALAPPDATA "Cuvio"
    if (Test-Path -LiteralPath $LegacyData) {
        New-Item -ItemType Directory -Force -Path $NewData | Out-Null
        Get-ChildItem -LiteralPath $LegacyData -Force | Where-Object { $_.Name -ne "Runtime" } | ForEach-Object {
            $Destination = Join-Path $NewData $_.Name
            if (-not (Test-Path -LiteralPath $Destination)) {
                try { Move-Item -LiteralPath $_.FullName -Destination $Destination -Force } catch { }
            }
        }
    }
}
$RuntimeRoot = if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Join-Path $Root ".cuvio-runtime"
} elseif ((-not (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA "Cuvio\Runtime"))) -and (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA "CutDeck\Runtime"))) {
    Join-Path $env:LOCALAPPDATA "CutDeck\Runtime"
} else {
    Join-Path $env:LOCALAPPDATA "Cuvio\Runtime"
}
$VenvPath = Join-Path $RuntimeRoot "PythonEnv"
$VenvPython = Join-Path $VenvPath "Scripts\python.exe"
$VenvPythonW = Join-Path $VenvPath "Scripts\pythonw.exe"
$RuntimeMarker = Join-Path $VenvPath "cuvio-requirements.sha256"
$LegacyMarker = Join-Path $VenvPath "cutdeck-requirements.sha256"
if ((-not (Test-Path -LiteralPath $RuntimeMarker)) -and (Test-Path -LiteralPath $LegacyMarker)) {
    Copy-Item -LiteralPath $LegacyMarker -Destination $RuntimeMarker -Force
}
$RuntimePointer = Join-Path $Root "cuvio-runtime.txt"
$RequirementsPath = Join-Path $Root "requirements.txt"

Set-Content -LiteralPath $LogPath -Value "Cuvio V1.13.0 - journal d'installation" -Encoding UTF8

function Write-InstallLog {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $Message
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
}

function Format-NativeArgument {
    param([string]$Value)
    if ($Value -match '[\s"]') {
        return '"' + ($Value -replace '"', '\"') + '"'
    }
    return $Value
}

function Invoke-LoggedNative {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [switch]$AllowFailure
    )

    $shownArguments = ($Arguments | ForEach-Object { Format-NativeArgument $_ }) -join " "
    Write-InstallLog ("Commande : {0} {1}" -f $FilePath, $shownArguments)

    # With $ErrorActionPreference=Stop, Python writes its traceback to the
    # PowerShell error stream and PowerShell aborts before exposing the exit
    # code.  That made ensurepip's intended fallback unreachable.  Native
    # commands must always be allowed to finish so their code can be tested.
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $exitCode = 1
    try {
        & $FilePath @Arguments 2>&1 | ForEach-Object {
            if ($null -ne $_ -and "$($_)".Length -gt 0) {
                Write-InstallLog "$($_)"
            }
        }
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($exitCode -ne 0 -and -not $AllowFailure) {
        throw "La commande a echoue avec le code $exitCode : $FilePath"
    }
    return [int]$exitCode
}

function New-PythonCandidates {
    $items = @()
    $pyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($null -ne $pyLauncher) {
        $items += [pscustomobject]@{ Exe = $pyLauncher.Source; Prefix = @("-3.12"); Label = "Python Launcher 3.12" }
        $items += [pscustomobject]@{ Exe = $pyLauncher.Source; Prefix = @("-3.11"); Label = "Python Launcher 3.11" }
    }

    $explicitPaths = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe")
    )
    foreach ($path in $explicitPaths) {
        if (Test-Path -LiteralPath $path) {
            $items += [pscustomobject]@{ Exe = $path; Prefix = @(); Label = $path }
        }
    }

    $pathPython = Get-Command "python.exe" -ErrorAction SilentlyContinue
    if ($null -ne $pathPython) {
        $items += [pscustomobject]@{ Exe = $pathPython.Source; Prefix = @(); Label = "Python du PATH" }
    }
    return $items
}

function Find-CompatiblePython {
    foreach ($candidate in @(New-PythonCandidates)) {
        try {
            $arguments = @($candidate.Prefix) + @(
                "-c",
                "import sys; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor)+'|'+sys.executable)"
            )
            $result = & $candidate.Exe @arguments 2>$null
            if ($LASTEXITCODE -ne 0 -or $null -eq $result) {
                continue
            }
            $line = @($result)[-1].ToString().Trim()
            $parts = $line -split '\|', 2
            if ($parts.Count -eq 2 -and $parts[0] -in @("3.11", "3.12")) {
                Write-InstallLog ("Interpreteur retenu : {0} ({1}, {2})" -f $candidate.Label, $parts[0], $parts[1])
                return $candidate
            }
        }
        catch {
            Write-InstallLog ("Interpreteur ignore : {0} ({1})" -f $candidate.Label, $_.Exception.Message)
        }
    }
    return $null
}

function Remove-PartialEnvironment {
    if (-not (Test-Path -LiteralPath $VenvPath)) {
        return
    }
    Write-InstallLog "Remplacement du moteur Python Cuvio incomplet ou obsolete..."
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Remove-Item -LiteralPath $VenvPath -Recurse -Force
            break
        }
        catch {
            if ($attempt -eq 3) {
                throw "Impossible de remplacer .venv. Fermez Cuvio et toute console qui l'utilise, puis relancez l'installation."
            }
            Start-Sleep -Milliseconds 500
        }
    }
}

function Install-PipFallback {
    $getPipPath = Join-Path $env:TEMP "cuvio-get-pip.py"
    Write-InstallLog "ensurepip a echoue. Telechargement du programme officiel get-pip.py..."
    Remove-Item -LiteralPath $getPipPath -Force -ErrorAction SilentlyContinue
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPipPath
    }
    catch {
        Write-InstallLog ("Invoke-WebRequest a echoue : {0}" -f $_.Exception.Message)
        $curl = Get-Command "curl.exe" -ErrorAction SilentlyContinue
        if ($null -eq $curl) {
            throw "Impossible de telecharger get-pip.py. Verifiez la connexion Internet ou l'antivirus."
        }
        $curlCode = Invoke-LoggedNative -FilePath $curl.Source -Arguments @(
            "--fail", "--location", "--retry", "2", "--output", $getPipPath,
            "https://bootstrap.pypa.io/get-pip.py"
        ) -AllowFailure
        if ($curlCode -ne 0) {
            throw "Impossible de telecharger get-pip.py. Verifiez la connexion Internet ou l'antivirus."
        }
    }

    if (-not (Test-Path -LiteralPath $getPipPath)) {
        throw "get-pip.py n'a pas ete telecharge."
    }
    try {
        Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            $getPipPath, "--disable-pip-version-check"
        ) -AllowFailure | Out-Null
    }
    finally {
        Remove-Item -LiteralPath $getPipPath -Force -ErrorAction SilentlyContinue
    }
}

Write-Host ""
Write-Host "=========================================="
    Write-Host "     Installation de Cuvio V1.13.0"
Write-Host "=========================================="
Write-Host ""

try {
    if (-not (Test-Path -LiteralPath $RequirementsPath)) {
        throw "requirements.txt est absent. Extrayez entierement le ZIP avant de lancer l'installateur."
    }
    $NativeCompositor = Join-Path $Root "resources\native\cutdeck_transition_compositor.dll"
    if (-not (Test-Path -LiteralPath $NativeCompositor)) {
        throw "Le compositeur natif de transitions est absent. Extrayez de nouveau entierement le ZIP."
    }
    $NativeTitleRenderer = Join-Path $Root "resources\native\cutdeck_text_renderer.dll"
    if (Test-Path -LiteralPath $NativeTitleRenderer) {
        Write-InstallLog "Moteur natif DirectWrite/Direct2D detecte."
    }
    else {
        Write-InstallLog "AVERTISSEMENT : DLL DirectWrite absente ; les titres utiliseront le repli Qt CPU integre."
    }
    $BundledFonts = Join-Path $Root "resources\fonts"
    $RequiredFonts = @(
        "Inter-Variable.ttf", "Inter-Italic-Variable.ttf",
        "Manrope-Variable.ttf", "Oswald-Variable.ttf",
        "PlayfairDisplay-Variable.ttf", "PlayfairDisplay-Italic-Variable.ttf",
        "Lora-Variable.ttf", "Lora-Italic-Variable.ttf",
        "SpaceGrotesk-Variable.ttf", "ArchivoBlack-Regular.ttf",
        "JetBrainsMono-Variable.ttf", "JetBrainsMono-Italic-Variable.ttf",
        "Poppins-Bold.ttf", "Poppins-Black.ttf", "Poppins-BlackItalic.ttf",
        "Heebo-SemiBold.ttf", "Heebo-Bold.ttf", "Heebo-ExtraBold.ttf",
        "Montserrat-Bold.ttf", "Montserrat-Black.ttf",
        "Anton-Regular.ttf", "BarlowCondensed-BoldItalic.ttf", "BarlowCondensed-BlackItalic.ttf",
        "Raleway-BlackItalic.ttf", "PermanentMarker-Regular.ttf",
        "SofiaSansExtraCondensed-BlackItalic.ttf", "Bangers-Regular.ttf",
        "Unbounded-ExtraBold.ttf"
    )
    foreach ($FontFile in $RequiredFonts) {
        if (-not (Test-Path -LiteralPath (Join-Path $BundledFonts $FontFile))) {
            throw "Police integree absente : $FontFile. Extrayez de nouveau entierement le ZIP."
        }
    }
    $RequiredFontLicenses = @(
        "OFL-inter.txt", "OFL-manrope.txt", "OFL-oswald.txt",
        "OFL-playfairdisplay.txt", "OFL-lora.txt", "OFL-spacegrotesk.txt",
        "OFL-archivoblack.txt", "OFL-jetbrainsmono.txt",
        "OFL-poppins.txt", "OFL-heebo.txt", "OFL-montserrat.txt", "OFL-anton.txt",
        "OFL-barlowcondensed.txt", "OFL-raleway.txt", "APACHE-permanentmarker.txt",
        "OFL-sofiasansextracondensed.txt", "OFL-bangers.txt", "OFL-unbounded.txt"
    )
    foreach ($LicenseFile in $RequiredFontLicenses) {
        $LicensePath = Join-Path (Join-Path $BundledFonts "licenses") $LicenseFile
        if (-not (Test-Path -LiteralPath $LicensePath)) {
            throw "Licence de police absente : $LicenseFile. Extrayez de nouveau entierement le ZIP."
        }
    }
    Write-InstallLog "Pack de 18 polices libres detecte."

    # Des variables Python/pip globales peuvent casser ensurepip dans un environnement virtuel.
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:PIP_REQUIRE_VIRTUALENV = $null

    $python = Find-CompatiblePython
    if ($null -eq $python) {
        $winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
        if ($null -eq $winget) {
            throw "Cuvio necessite Python 3.11 ou 3.12. Installez Python 3.12 depuis python.org puis relancez ce fichier."
        }
        Write-InstallLog "Python 3.11/3.12 absent. Installation de Python 3.12 avec winget..."
        $wingetCode = Invoke-LoggedNative -FilePath $winget.Source -Arguments @(
            "install", "--id", "Python.Python.3.12", "-e",
            "--accept-package-agreements", "--accept-source-agreements"
        ) -AllowFailure
        if ($wingetCode -ne 0) {
            throw "L'installation automatique de Python 3.12 a echoue."
        }
        $python = Find-CompatiblePython
        if ($null -eq $python) {
            throw "Python 3.12 est installe mais pas encore detecte. Fermez cette fenetre et relancez INSTALLER_CUVIO.bat."
        }
    }

    $requirementsHash = (Get-FileHash -LiteralPath $RequirementsPath -Algorithm SHA256).Hash
    $runtimeReady = $false
    $validationCode = "import importlib.util, pathlib; names=('PySide6','cuvio','cv2','faster_whisper'); specs={name: importlib.util.find_spec(name) for name in names}; cv=specs['cv2']; root=pathlib.Path(next(iter(cv.submodule_search_locations))) if cv and cv.submodule_search_locations else pathlib.Path(); cascade=root/'data'/'haarcascade_frontalface_default.xml'; raise SystemExit(0 if all(specs.values()) and cascade.is_file() else 1)"

    if ((Test-Path -LiteralPath $VenvPython) -and (Test-Path -LiteralPath $RuntimeMarker)) {
        $savedHash = [string](Get-Content -LiteralPath $RuntimeMarker -Raw -ErrorAction SilentlyContinue)
        $savedHash = $savedHash.Trim()
        if ($savedHash -eq $requirementsHash) {
            $env:PYTHONPATH = Join-Path $Root "src"
            $reuseCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
                "-c", $validationCode
            ) -AllowFailure
            $env:PYTHONPATH = $null
            if ($reuseCode -eq 0) {
                $runtimeReady = $true
                Write-InstallLog "Moteur Cuvio deja installe et compatible : reutilisation immediate."
            }
        }
    }

    if (-not $runtimeReady) {
        Remove-PartialEnvironment
        New-Item -ItemType Directory -Path $RuntimeRoot -Force | Out-Null
        Write-InstallLog "Creation du moteur Python partage de Cuvio..."
        $venvArguments = @($python.Prefix) + @("-m", "venv", "--without-pip", $VenvPath)
        Invoke-LoggedNative -FilePath $python.Exe -Arguments $venvArguments | Out-Null
        if (-not (Test-Path -LiteralPath $VenvPython)) {
            throw "L'environnement a ete cree sans executable Python utilisable."
        }

        $versionCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c", "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 11), (3, 12)) else 1)"
        ) -AllowFailure
        if ($versionCode -ne 0) {
            throw "La version de Python de l'environnement Cuvio est incompatible."
        }

        # Le pip du Python principal sait installer directement dans un venv
        # sans y copier puis mettre a jour pip. Cela retire deux longues etapes
        # qui prenaient plus de deux minutes sur la machine de test.
        $basePipArguments = @($python.Prefix) + @("-m", "pip", "--version")
        $basePipCode = Invoke-LoggedNative -FilePath $python.Exe -Arguments $basePipArguments -AllowFailure
        $installCode = 1
        if ($basePipCode -eq 0) {
            Write-InstallLog "Installation des composants dans le moteur partage..."
            $installArguments = @($python.Prefix) + @(
                "-m", "pip", "--python", $VenvPython, "install",
                "--disable-pip-version-check", "--only-binary=:all:",
                "-r", $RequirementsPath
            )
            $installCode = Invoke-LoggedNative -FilePath $python.Exe -Arguments $installArguments -AllowFailure
        }

        if ($installCode -ne 0) {
            Write-InstallLog "Installation directe indisponible : utilisation de la methode de secours..."
            $ensureCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
                "-m", "ensurepip", "--default-pip"
            ) -AllowFailure
            if ($ensureCode -ne 0) {
                Install-PipFallback
            }
            Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
                "-m", "pip", "install", "--disable-pip-version-check",
                "--only-binary=:all:", "-r", $RequirementsPath
            ) | Out-Null
        }

        # find_spec controle l'installation sans charger PySide, OpenCV et
        # Whisper. Leur premier import prenait a lui seul environ 90 secondes.
        $env:PYTHONPATH = Join-Path $Root "src"
        Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c", $validationCode
        ) | Out-Null
        $env:PYTHONPATH = $null
        Set-Content -LiteralPath $RuntimeMarker -Value $requirementsHash -Encoding ASCII
        $runtimeReady = $true
    }

    if (-not $runtimeReady -or -not (Test-Path -LiteralPath $VenvPythonW)) {
        throw "Le moteur Python partage de Cuvio reste incomplet."
    }

    # V0.12.3 : ONNX Runtime DirectML (détourage sur la carte graphique, toutes
    # marques). Il remplace l'ONNX Runtime processeur installé par Whisper (il
    # contient aussi la version processeur). Facultatif : en cas d'échec, le
    # détourage tourne sur le processeur.
    $dmlCheck = "import onnxruntime as o; raise SystemExit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)"
    $dmlCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @("-c", $dmlCheck) -AllowFailure
    if ($dmlCode -ne 0) {
        Write-InstallLog "Installation du detourage sur carte graphique (ONNX Runtime DirectML, 25 Mo)..."
        Write-Host "     Detourage sur carte graphique : telechargement (25 Mo)..."
        $dmlArguments = @($python.Prefix) + @(
            "-m", "pip", "--python", $VenvPython, "install",
            "--disable-pip-version-check", "--only-binary=:all:",
            "--no-deps", "--force-reinstall", "onnxruntime-directml==1.24.4"
        )
        $dmlInstall = Invoke-LoggedNative -FilePath $python.Exe -Arguments $dmlArguments -AllowFailure
        if ($dmlInstall -ne 0) {
            $dmlInstall = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
                "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:",
                "--no-deps", "--force-reinstall", "onnxruntime-directml==1.24.4"
            ) -AllowFailure
        }
        $dmlCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @("-c", $dmlCheck) -AllowFailure
        if ($dmlCode -eq 0) {
            Write-InstallLog "Detourage sur carte graphique : pret."
        }
        else {
            Write-InstallLog "Detourage sur carte graphique indisponible : il utilisera le processeur."
        }
    }
    Set-Content -LiteralPath $RuntimePointer -Value $VenvPythonW -Encoding ASCII

    # Charge réellement la DLL avec le même adaptateur ctypes que Cuvio.
    # Une architecture incorrecte, une dépendance manquante ou une ABI invalide
    # est ainsi détectée pendant l'installation au lieu d'activer silencieusement
    # le repli Qt lors du premier titre.
    $env:PYTHONPATH = Join-Path $Root "src"
    $env:CUVIO_TITLE_NATIVE_LIBRARY = $NativeTitleRenderer
    try {
        Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c",
            "from cuvio.core.models import ProjectSettings, TitleClip; from cuvio.services.title_texture_cache import NativeTitleTextureRenderer; r=NativeTitleTextureRenderer(); t=TitleClip(id='install-smoke', text='Cuvio'); t.style.font_family='Inter'; out=r.render(t, ProjectSettings(width=640, height=360)); ok=r.identity.startswith('cutdeck-text-renderer-0.4.7.6.1-abi1') and out.width>0 and out.height>0 and any(out.bgra_premultiplied[3::4]); print('Moteur titres natif : '+r.identity); raise SystemExit(0 if ok else 1)"
        ) | Out-Null
    }
    finally {
        $env:CUVIO_TITLE_NATIVE_LIBRARY = $null
        $env:PYTHONPATH = $null
    }

    # --- V0.4.8.3.1 : carte graphique NVIDIA pour la transcription -------------
    # CTranslate2 detecte la carte mais il lui faut cuBLAS 12 et cuDNN 9.
    # Installes UNE fois dans Runtime\GpuCuda12 (hors du moteur Python), donc
    # conserves par toutes les versions suivantes de Cuvio.
    $GpuDir = Join-Path $RuntimeRoot "GpuCuda12"
    $GpuMarker = Join-Path $GpuDir "cuvio-gpu.ok"
    $LegacyGpuMarker = Join-Path $GpuDir "cutdeck-gpu.ok"
    if ((-not (Test-Path -LiteralPath $GpuMarker)) -and (Test-Path -LiteralPath $LegacyGpuMarker)) {
        Copy-Item -LiteralPath $LegacyGpuMarker -Destination $GpuMarker -Force
    }
    $nvidiaSmi = Get-Command "nvidia-smi.exe" -ErrorAction SilentlyContinue
    if ($null -eq $nvidiaSmi -and -not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $candidateSmi = Join-Path $env:SystemRoot "System32\nvidia-smi.exe"
        if (Test-Path -LiteralPath $candidateSmi) { $nvidiaSmi = Get-Item -LiteralPath $candidateSmi }
    }
    if ($null -eq $nvidiaSmi) {
        Write-InstallLog "Pas de carte NVIDIA detectee : la transcription utilisera le processeur."
    }
    else {
        $cublasDll = Join-Path $GpuDir "nvidia\cublas\bin\cublas64_12.dll"
        $cudnnDll = Join-Path $GpuDir "nvidia\cudnn\bin\cudnn64_9.dll"
        if ((Test-Path -LiteralPath $GpuMarker) -and (Test-Path -LiteralPath $cublasDll) -and (Test-Path -LiteralPath $cudnnDll)) {
            Write-InstallLog "Bibliotheques GPU (CUDA 12) deja installees : reutilisation."
        }
        else {
            Write-InstallLog "Carte NVIDIA detectee : installation unique des bibliotheques GPU (~1,3 Go, quelques minutes)..."
            New-Item -ItemType Directory -Path $GpuDir -Force | Out-Null
            # cuDNN doit avoir EXACTEMENT la version de la petite DLL cudnn64_9
            # fournie avec CTranslate2, sinon cuDNN refuse ses sous-bibliotheques.
            $cudnnRequirement = "nvidia-cudnn-cu12>=9.1,<10"
            $bundledCudnn = Join-Path $VenvPath "Lib\site-packages\ctranslate2\cudnn64_9.dll"
            if (Test-Path -LiteralPath $bundledCudnn) {
                $cudnnVersion = [string](Get-Item -LiteralPath $bundledCudnn).VersionInfo.FileVersion
                if ($cudnnVersion -match '^9\.\d+\.\d+\.\d+$') {
                    $cudnnRequirement = "nvidia-cudnn-cu12==$cudnnVersion"
                    Write-InstallLog "cuDNN fourni par CTranslate2 : $cudnnVersion"
                }
            }
            $gpuPackages = @("nvidia-cublas-cu12>=12.4,<13", $cudnnRequirement)
            $gpuCode = 1
            $basePipCode = Invoke-LoggedNative -FilePath $python.Exe -Arguments (@($python.Prefix) + @("-m", "pip", "--version")) -AllowFailure
            if ($basePipCode -eq 0) {
                $gpuArguments = @($python.Prefix) + @(
                    "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "--upgrade", "--target", $GpuDir
                ) + $gpuPackages
                $gpuCode = Invoke-LoggedNative -FilePath $python.Exe -Arguments $gpuArguments -AllowFailure
            }
            if ($gpuCode -ne 0 -and $cudnnRequirement -ne "nvidia-cudnn-cu12>=9.1,<10") {
                Write-InstallLog "Version exacte de cuDNN indisponible : essai de la derniere cuDNN 9."
                $gpuPackages = @("nvidia-cublas-cu12>=12.4,<13", "nvidia-cudnn-cu12>=9.1,<10")
                if ($basePipCode -eq 0) {
                    $gpuArguments = @($python.Prefix) + @(
                        "-m", "pip", "install", "--disable-pip-version-check",
                        "--only-binary=:all:", "--upgrade", "--target", $GpuDir
                    ) + $gpuPackages
                    $gpuCode = Invoke-LoggedNative -FilePath $python.Exe -Arguments $gpuArguments -AllowFailure
                }
            }
            if ($gpuCode -ne 0) {
                $gpuArguments = @(
                    "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "--upgrade", "--target", $GpuDir
                ) + $gpuPackages
                $gpuCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments $gpuArguments -AllowFailure
            }
            if ($gpuCode -eq 0 -and (Test-Path -LiteralPath $cublasDll) -and (Test-Path -LiteralPath $cudnnDll)) {
                Set-Content -LiteralPath $GpuMarker -Value "cuda12" -Encoding ASCII
                Write-InstallLog "Bibliotheques GPU installees."
            }
            else {
                Write-InstallLog "AVERTISSEMENT : bibliotheques GPU non installees ; la transcription utilisera le processeur."
            }
        }
        $env:PYTHONPATH = Join-Path $Root "src"
        Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c",
            "from cuvio.services.transcription_service import prepare_cuda_runtime, transcription_device; s=prepare_cuda_runtime(); d=transcription_device(); print('Transcription : '+('carte graphique NVIDIA' if d[0]=='cuda' else 'processeur')); print(s)"
        ) -AllowFailure | Out-Null
        $env:PYTHONPATH = $null
    }

    # --- V0.4.8.3.1 : modele de transcription telecharge une seule fois -------
    # %LOCALAPPDATA%\Cuvio\models\whisper est partage par toutes les
    # versions : s'il est deja present, rien n'est retelecharge.
    if ($env:CUVIO_SKIP_MODEL_DOWNLOAD -ne "1") {
        Write-InstallLog "Verification du modele de transcription (telechargement unique ~1,6 Go si absent)..."
        $env:PYTHONPATH = Join-Path $Root "src"
        $modelCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c",
            "from cuvio.services.transcription_service import FAST_MODEL, default_model_directory, model_is_downloaded; d=default_model_directory(); d.mkdir(parents=True, exist_ok=True); present=model_is_downloaded(FAST_MODEL, d); print('Modele deja present, aucun telechargement.' if present else 'Telechargement du modele...'); exec('if not present:\n from faster_whisper.utils import download_model\n download_model(FAST_MODEL, cache_dir=str(d))'); print('Modele de transcription pret : '+str(d)); raise SystemExit(0 if model_is_downloaded(FAST_MODEL, d) else 1)"
        ) -AllowFailure
        $env:PYTHONPATH = $null
        if ($modelCode -ne 0) {
            Write-InstallLog "AVERTISSEMENT : modele non telecharge ; il le sera a la premiere transcription."
        }
    }

    # --- V0.13.0 : modeles de traduction francais <-> anglais (~70 Mo) -------
    # Les autres paires sont telechargees a la premiere traduction.
    if ($env:CUVIO_SKIP_MODEL_DOWNLOAD -ne "1") {
        Write-InstallLog "Modeles de traduction francais <-> anglais (telechargement unique)..."
        $env:PYTHONPATH = Join-Path $Root "src"
        $translationCode = Invoke-LoggedNative -FilePath $VenvPython -Arguments @(
            "-c",
            "from fxtranslate import discovery; from cuvio.services.translation_service import default_translation_directory; d=default_translation_directory(); d.mkdir(parents=True, exist_ok=True); [discovery.add_models(a, b, cache_dir=str(d)) for a, b in (('fr','en'),('en','fr'))]; print('Modeles de traduction prets : '+str(d))"
        ) -AllowFailure
        $env:PYTHONPATH = $null
        if ($translationCode -ne 0) {
            Write-InstallLog "AVERTISSEMENT : modeles de traduction non telecharges ; ils le seront a la premiere traduction."
        }
    }

    $ffmpeg = Get-Command "ffmpeg.exe" -ErrorAction SilentlyContinue
    $bundledFfmpeg = Join-Path $Root "tools\ffmpeg.exe"
    if ($null -eq $ffmpeg -and -not (Test-Path -LiteralPath $bundledFfmpeg)) {
        $winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
        if ($null -eq $winget) {
            throw "Cuvio est installe, mais FFmpeg manque et winget est indisponible."
        }
        Write-InstallLog "FFmpeg absent. Installation avec winget..."
        $ffmpegCode = Invoke-LoggedNative -FilePath $winget.Source -Arguments @(
            "install", "--id", "Gyan.FFmpeg", "-e",
            "--accept-package-agreements", "--accept-source-agreements"
        ) -AllowFailure
        if ($ffmpegCode -ne 0) {
            throw "Cuvio est installe, mais l'installation de FFmpeg a echoue."
        }
    }

    Write-InstallLog "Installation terminee et validee."
    Write-Host ""
    Write-Host "Installation terminee."
    Write-Host "Utilisez LANCER_CUVIO.bat pour ouvrir le logiciel."
    Write-Host "Journal : $LogPath"
    exit 0
}
catch {
    $message = $_.Exception.Message
    Write-InstallLog ("ERREUR : {0}" -f $message)
    Write-Host ""
    Write-Host "L'installation n'a pas abouti." -ForegroundColor Red
    Write-Host $message -ForegroundColor Red
    Write-Host "Envoyez le fichier suivant pour le diagnostic :"
    Write-Host $LogPath
    exit 1
}

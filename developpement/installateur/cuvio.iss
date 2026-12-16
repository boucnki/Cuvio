; Cuvio - installateur Windows (Inno Setup 6). Compilé par CONSTRUIRE_INSTALLATEUR.bat.
; Installation par utilisateur : aucun droit administrateur n'est demandé.
#ifndef Version
  #define Version "1.0.0"
#endif
#ifndef Payload
  #define Payload "..\..\build\payload"
#endif
#ifndef OutDir
  #define OutDir "..\..\build\sortie"
#endif

[Setup]
AppId={{6F1D4C2E-7B3A-4E8D-9C55-0C1D10000001}
AppName=Cuvio
AppVersion={#Version}
AppVerName=Cuvio {#Version}
AppPublisher=Cuvio
DefaultDirName={autopf}\Cuvio
DefaultGroupName=Cuvio
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile={#Payload}\resources\icons\cuvio.ico
UninstallDisplayIcon={app}\Cuvio.exe
OutputDir={#OutDir}
OutputBaseFilename=Cuvio-Setup-{#Version}
Compression=lzma2/max
SolidCompression=yes
DisableProgramGroupPage=yes
CloseApplications=yes
AllowNoIcons=yes

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "Créer un raccourci sur le Bureau"; GroupDescription: "Raccourcis :"
Name: "models"; Description: "Télécharger maintenant les modèles d'IA (transcription, traduction ; environ 1,7 Go)"; GroupDescription: "Premier lancement :"; Flags: unchecked

[InstallDelete]
; une mise à jour remplace entièrement le code (les données dans %LOCALAPPDATA%\Cuvio sont conservées)
Type: filesandordirs; Name: "{app}\src"
Type: filesandordirs; Name: "{app}\update-staging"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Cuvio"; Filename: "{app}\Cuvio.exe"; WorkingDir: "{app}"; IconFilename: "{app}\Cuvio.exe"; AppUserModelID: "Cuvio.VideoEditor"
Name: "{autodesktop}\Cuvio"; Filename: "{app}\Cuvio.exe"; WorkingDir: "{app}"; IconFilename: "{app}\Cuvio.exe"; AppUserModelID: "Cuvio.VideoEditor"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\python.exe"; Parameters: "-m cuvio.firstrun"; WorkingDir: "{app}"; Tasks: models; Flags: runhidden waituntilterminated; StatusMsg: "Téléchargement des modèles d'IA (peut être long)..."
Filename: "{app}\Cuvio.exe"; Description: "Lancer Cuvio"; Flags: nowait postinstall skipifsilent

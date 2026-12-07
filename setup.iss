#ifndef Wersja
  #define Wersja "4.0"
#endif

[Setup]
AppId={{6F1C2B7A-4D3E-4B8A-9C21-7E5D2A9B1F30}
AppName=Przeglądarka zdjęć
AppVersion={#Wersja}
AppVerName=Przeglądarka zdjęć {#Wersja}
DefaultDirName={autopf}\Przegladarka Zdjec
DefaultGroupName=Przeglądarka zdjęć
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=Output
OutputBaseFilename=Przegladarka_Zdjec_Instalator
SetupIconFile=ikona.ico
UninstallDisplayIcon={app}\Przegladarka_Zdjec.exe
UninstallDisplayName=Przeglądarka zdjęć
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Przegladarka_Zdjec\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Przeglądarka zdjęć"; Filename: "{app}\Przegladarka_Zdjec.exe"
Name: "{autodesktop}\Przeglądarka zdjęć"; Filename: "{app}\Przegladarka_Zdjec.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Przegladarka_Zdjec.exe"; Description: "Uruchom Przeglądarkę zdjęć"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Przegladarka_Zdjec.exe"; Flags: nowait; Check: WizardSilent

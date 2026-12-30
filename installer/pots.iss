; Собирается скриптом build.ps1 (ISCC /DAppVersion=x.y.z pots.iss)
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Объём сосудов"

[Setup]
AppId={{6E0B4E0B-0C5B-4C0E-9A53-7D3C1F2A8B41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
DefaultDirName={autopf}\Pots
DisableProgramGroupPage=yes
; Ставится для текущего пользователя, права администратора не нужны
PrivilegesRequired=lowest
CloseApplications=force
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=Pots-Setup-{#AppVersion}
SetupIconFile=pots.ico
UninstallDisplayIcon={app}\Pots.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; Чистим библиотеки прежней версии при обновлении
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\Pots\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\examples\*"; DestDir: "{app}\examples"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\Pots.exe"; WorkingDir: "{userdocs}"
Name: "{autoprograms}\{#AppName} - пример"; Filename: "{app}\Pots.exe"; Parameters: """{app}\examples\vessels.pots.json"""; WorkingDir: "{userdocs}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Pots.exe"; WorkingDir: "{userdocs}"; Tasks: desktopicon

[Run]
Filename: "{app}\Pots.exe"; WorkingDir: "{userdocs}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; Обновление из программы: тихая установка и повторный запуск
Filename: "{app}\Pots.exe"; WorkingDir: "{userdocs}"; Flags: nowait; Check: Relaunch

[Code]
function Relaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

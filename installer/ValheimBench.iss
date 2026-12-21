; ValheimBench installer script (Inno Setup 6.7+)
; Build: ISCC.exe installer\ValheimBench.iss   (or run installer\build_installer.ps1)

#define MyAppName "ValheimBench"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "ValheimBench"
#define MyAppExeName "ValheimBench.exe"
#define MyAppId "{{13C94447-3090-43CD-839C-A713C9105DAE}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion=1.0.0.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; Keep the app started at the end of setup free of RedirectionGuard so it can
; traverse reparse points inside server folders created by other tools.
RedirectionGuard=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..
OutputBaseFilename=ValheimBenchSetup-{#MyAppVersion}
SetupIconFile=..\assets\ValheimBench.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
UsePreviousTasks=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\ValheimBench.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; DestName: "README.txt"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Comment: "{#MyAppName} - Valheim dedicated server manager"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir, ServerDir: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    DataDir := ExpandConstant('{app}\data');
    ServerDir := ExpandConstant('{app}\server');
    if DirExists(DataDir) or DirExists(ServerDir) then
    begin
      if SuppressibleMsgBox(
           'Also delete your ValheimBench data?' + #13#10#13#10 +
           'This removes saved worlds, server files, backups, logs and settings from:' + #13#10 +
           ExpandConstant('{app}') + #13#10#13#10 +
           'Choose No to keep them for a future reinstall.',
           mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      begin
        DelTree(DataDir, True, True, True);
        DelTree(ServerDir, True, True, True);
      end;
    end;
  end;
end;

; DevRoom — Windows installer script (Inno Setup 6/7)
; Build with: ISCC.exe /DMyAppVersion=0.0.1 /DMyAppVersionNumeric=0.0.1.0 installer\DevRoom.iss
; or simply:  python build_devroom_exe.py   (passes the version from app/version.py)
;
; Installs PER-USER into %LOCALAPPDATA%\Programs\DevRoom so the in-app silent
; auto-updater can replace files without an administrator prompt (no UAC).

#ifndef MyAppVersion
  #define MyAppVersion "0.0.1"
#endif
#ifndef MyAppVersionNumeric
  #define MyAppVersionNumeric "0.0.1.0"
#endif

#define MyAppName "DevRoom"
#define MyAppPublisher "DevRoom"
#define MyAppExeName "DevRoom.exe"
#define MyAppId "{{8E2B6A54-6B0F-4D1A-9D2E-2B7E0D9A4C31}"
#define MyAppTagline "MADE IN IRAN! - Created by SoloDev"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright=Copyright (c) DevRoom Contributors - GPL-3.0-or-later
AppComments={#MyAppTagline} - Free & open source, forever.
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} {#MyAppVersion} Setup
VersionInfoVersion={#MyAppVersionNumeric}
VersionInfoProductVersion={#MyAppVersionNumeric}
VersionInfoProductTextVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoCopyright=Copyright (c) DevRoom Contributors - GPL-3.0-or-later
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableReadyPage=no
PrivilegesRequired=lowest
UsePreviousAppDir=no
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
OutputDir=..\output
OutputBaseFilename=DevRoom-Setup-{#MyAppVersion}
SetupIconFile=..\assets\icons\logo.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} {#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\output\DevRoom\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

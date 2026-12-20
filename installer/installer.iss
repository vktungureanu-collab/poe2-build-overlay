; Inno Setup script. Built by .github/workflows/release.yml (APP_VERSION env var).
#define MyAppName "PoE2 Build Overlay"
#define MyAppExe "PoE2BuildOverlay.exe"
#define MyAppVersion GetEnv("APP_VERSION")
#if MyAppVersion == ""
  #define MyAppVersion "0.0.0"
#endif

[Setup]
AppId={{8C2B6F4E-5E1A-4F0B-9B7E-2D4C3A1F9E10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=vktungureanu-collab
AppPublisherURL=https://github.com/vktungureanu-collab/poe2-build-overlay
DefaultDirName={localappdata}\Programs\PoE2BuildOverlay
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=PoE2BuildOverlay-Setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Start automatically with Windows"; Flags: unchecked

[InstallDelete]
; clear the previous version's bundled files so updates don't leave stale ones
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\PoE2BuildOverlay\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PoE2BuildOverlay"; ValueData: """{app}\{#MyAppExe}"""; Flags: uninsdeletevalue; Tasks: startup

[Run]
; no skipifsilent: after a silent auto-update the app starts again by itself
Filename: "{app}\{#MyAppExe}"; Description: "Start {#MyAppName}"; Flags: nowait postinstall

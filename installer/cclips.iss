; Inno Setup script for cclips. Build with make_installer.bat (or open in the Inno Setup IDE).
; Version is passed in by make_installer.bat (/DAppVersion=x.y.z); falls back to the value below.
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{B7C1E3A2-5D4F-4A86-9C2E-6F1D0A7B3C11}
AppName=cclips
AppVersion={#AppVersion}
AppPublisher=cclips
DefaultDirName={autopf}\cclips
DefaultGroupName=cclips
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=cclips-setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\cclips.exe
SetupIconFile=..\assets\cclips.ico
WizardImageFile=wizard.bmp
WizardSmallImageFile=wizard_small.bmp
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start cclips when I sign in to Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "..\dist\cclips\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\cclips"; Filename: "{app}\cclips.exe"
Name: "{autodesktop}\cclips"; Filename: "{app}\cclips.exe"; Tasks: desktopicon
Name: "{userstartup}\cclips"; Filename: "{app}\cclips.exe"; Tasks: autostart

[Run]
Filename: "{app}\cclips.exe"; Description: "Launch cclips"; Flags: nowait postinstall skipifsilent
; Updating from inside cclips runs this installer silently: open cclips again afterwards.
Filename: "{app}\cclips.exe"; Flags: nowait; Check: WizardSilent

; Settings, logs and clips are kept on uninstall (they live in %APPDATA%\cclips and your clips folder).

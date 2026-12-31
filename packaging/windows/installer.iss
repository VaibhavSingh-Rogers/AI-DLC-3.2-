#define AppName "AI DLC"
#define AppVersion "3.2.0"
#ifndef AppSource
#define AppSource "..\..\dist\AI-DLC"
#endif

[Setup]
AppId={{61CB74CB-D333-4162-9FE5-CC2AA3D688B1}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\AI-DLC
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
OutputDir=..\..\dist\installer
OutputBaseFilename=AI-DLC-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\AI-DLC.exe

[Files]
Source: "{#AppSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\AI DLC"; Filename: "{app}\AI-DLC.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\AI DLC"; Filename: "{app}\AI-DLC.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\AI-DLC.exe"; Description: "Launch AI DLC"; Flags: postinstall nowait skipifsilent

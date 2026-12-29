; The Windows installer, made with Inno Setup. It needs no administrator rights.
[Setup]
AppId={{B8C2F0D1-6E7B-4C1B-9E53-0F2E6A4D7C11}
AppName=OpenFall
AppVersion={#Version}
AppPublisher=OpenFall contributors
AppPublisherURL=https://github.com/anastoyou/openfall
DefaultDirName={localappdata}\Programs\OpenFall
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\openfall\web\icon.ico
UninstallDisplayIcon={app}\OpenFall.exe
OutputDir=..\dist
OutputBaseFilename=OpenFall-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[InstallDelete]
; Files of an older version
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\OpenFall\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\OpenFall"; Filename: "{app}\OpenFall.exe"
Name: "{autodesktop}\OpenFall"; Filename: "{app}\OpenFall.exe"; Tasks: desktop

[Registry]
; OpenFall writes this when the user turns on "Start OpenFall when the computer starts"
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "OpenFall"; Flags: uninsdeletevalue

[Tasks]
Name: desktop; Description: "Put an icon on the desktop"

[Run]
Filename: "{app}\OpenFall.exe"; Description: "Start OpenFall"; Flags: nowait postinstall skipifsilent
; After an update that OpenFall has started itself, with the options it had before
Filename: "{app}\OpenFall.exe"; Parameters: "{param:startagain|}"; Flags: nowait; Check: StartsAgain

[Code]
function StartsAgain: Boolean;
begin
  Result := ExpandConstant('{param:startagain|}') <> '';
end;

// Windows does not let anybody write to a program that is running.
function IsRunning(Path: String): Boolean;
begin
  Result := False;
  if FileExists(Path) then
  try
    TFileStream.Create(Path, fmOpenReadWrite or fmShareExclusive).Free;
  except
    Result := True;
  end;
end;

// Close a running OpenFall before its files are replaced or removed.
procedure QuitApp;
var
  Code, Tries: Integer;
begin
  if FileExists(ExpandConstant('{app}\openfall-cli.exe')) then
  begin
    Exec(ExpandConstant('{app}\openfall-cli.exe'), 'quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
    Tries := 0;
    while (Tries < 60) and IsRunning(ExpandConstant('{app}\OpenFall.exe')) do
    begin
      Sleep(500);
      Tries := Tries + 1;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  QuitApp;
  Result := '';
end;

function InitializeUninstall: Boolean;
begin
  QuitApp;
  Result := True;
end;

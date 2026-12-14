#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{DD7F8D49-FCE3-48FB-92C1-5C37136FB820}
AppName=Job Agent
AppVersion={#AppVersion}
AppPublisher=Job Agent
AppPublisherURL=https://ai-job-agent-vm.tail89938f.ts.net
DefaultDirName={localappdata}\Programs\Job Agent
DefaultGroupName=Job Agent
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=JobAgentSetup
UninstallDisplayIcon={app}\JobAgent.exe
SetupIconFile=jobagent.ico
WizardStyle=modern
DisableWelcomePage=no
Compression=lzma2/normal
SolidCompression=yes
ChangesAssociations=yes
UsePreviousTasks=no
CloseApplications=no
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=Job Agent
VersionInfoDescription=Job Agent for Windows

[Messages]
WelcomeLabel2=Connect your own browser to Job Agent for LinkedIn sign-in, live activity and application review.%n%nSetup installs Job Agent for your Windows account. Your saved preferences and browser profiles stay on this PC.%n%nPlease exit Job Agent before updating.

[Tasks]
Name: "tor"; Description: "Open Job Agent and install the optional Tor privacy client over HTTPS"; GroupDescription: "Optional privacy for LinkedIn"; Flags: unchecked

[Files]
Source: "..\dist\JobAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autodesktop}\Job Agent"; Filename: "{app}\JobAgent.exe"; WorkingDir: "{app}"
Name: "{group}\Job Agent"; Filename: "{app}\JobAgent.exe"; WorkingDir: "{app}"

[Registry]
Root: HKCU; Subkey: "Software\Classes\jobagent"; ValueType: string; ValueData: "URL:Job Agent"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\jobagent"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\jobagent\DefaultIcon"; ValueType: string; ValueData: """{app}\JobAgent.exe"",0"
Root: HKCU; Subkey: "Software\Classes\jobagent\shell\open\command"; ValueType: string; ValueData: """{app}\JobAgent.exe"" --protocol ""%1"""

[Run]
Filename: "{app}\JobAgent.exe"; WorkingDir: "{app}"; Parameters: "--install-tor"; Tasks: tor; Flags: nowait skipifsilent
Filename: "{app}\JobAgent.exe"; WorkingDir: "{app}"; Description: "Open Job Agent"; Tasks: not tor; Flags: postinstall nowait skipifsilent

[Code]
function OpenEvent(Access: Cardinal; Inherit: Boolean; Name: string): THandle;
  external 'OpenEventW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function IsRunning: Boolean;
var
  Handle: THandle;
begin
  Handle := OpenEvent($00100000, False, 'Local\JobAgent.OpenDashboard.v1');
  Result := Handle <> 0;
  if Result then CloseHandle(Handle);
end;

function PrepareToInstall(var NeedsRestart: Boolean): string;
var
  Existing: string;
begin
  Result := '';
  if IsRunning then
    Result := 'Exit Job Agent before updating.'
  else if RegKeyExists(HKCU, 'Software\Classes\jobagent') then begin
    RegQueryStringValue(HKCU, 'Software\Classes\jobagent\shell\open\command', '', Existing);
    if CompareText(Existing, ExpandConstant('"{app}\JobAgent.exe" --protocol "%1"')) <> 0 then
      Result := 'A different application already owns the jobagent protocol. No changes made.';
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := not IsRunning;
  if not Result then SuppressibleMsgBox('Exit Job Agent before uninstalling.', mbError, MB_OK, IDOK);
end;

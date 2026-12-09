; MacWinShare - Windows installer (Inno Setup 6.3+)
;
; Build with:
;     iscc /DAppVersion=1.0.0 packaging\windows\installer.iss
;
; Expects PyInstaller to have produced dist\MacWinShare\ first; build.ps1 does
; both steps in order.
;
; What this installs, and why each piece is here:
;
;   * MacWinShare.exe and mws.exe, plus a bundled Python. Nothing on the PC
;     needs Python installed - that prerequisite is what the old PowerShell
;     installer could not remove.
;   * Two inbound firewall rules, on private and domain networks only. Without
;     them Windows silently drops the discovery beacons and the Mac never finds
;     the PC, which looks exactly like a pairing failure.
;   * A per-user Startup entry, so the bridge is running before the user thinks
;     about it.
;   * The pairing code, if it was entered during setup, so the PC joins the
;     group as part of installing rather than as a separate manual step.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

#define AppName        "MacWinShare"
#define AppDisplayName "OpenMacwin"
#define AppPublisher   "OpenMacwin"
#define DaemonExe      "MacWinShare.exe"
#define CliExe         "mws.exe"
#define TcpPort        "45789"
#define UdpPort        "45788"
#define RuleTcp        "MacWinShare (TCP)"
#define RuleUdp        "MacWinShare discovery (UDP)"
; Consumed and deleted by "mws pair --from-file", so the code never appears on a
; command line, where any process on the machine could read it.
#define CodeFile       "pairing-code.tmp"
; Must match autostart.WINDOWS_STARTUP_NAME.
#define StartupVbs     "MacWinShare.vbs"

[Setup]
; Never change AppId: it is how Windows recognises an upgrade rather than a
; second parallel installation.
AppId={{84D67C08-BE41-4962-8203-5AD99C3CFF51}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppDisplayName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppDisplayName}
UninstallDisplayIcon={app}\{#DaemonExe}
UninstallDisplayName={#AppDisplayName} {#AppVersion}
OutputDir=..\..\dist
OutputBaseFilename=MacWinShare-{#AppVersion}-Setup
SetupIconFile=MacWinShare.ico
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Program Files and the firewall both need administrator rights. Per-user work
; (the Startup entry, the config file) is done with runasoriginaluser so it lands
; in the profile of whoever launched setup, not the elevating account.
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
AllowNoIcons=yes
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Start {#AppName} automatically when I sign in"; GroupDescription: "Startup:"
Name: "firewall";  Description: "Allow {#AppName} through Windows Firewall on private networks"; GroupDescription: "Network:"
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
; The whole PyInstaller output folder: both executables plus the shared
; interpreter, cryptography and Pillow.
Source: "..\..\dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "tools\*.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "MacWinShare.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppDisplayName}";         Filename: "{app}\{#DaemonExe}"; Parameters: "start --quiet"; IconFilename: "{app}\MacWinShare.ico"; Comment: "Start the clipboard bridge in the background"
Name: "{group}\Pairing code";              Filename: "{app}\pairing-code.cmd"; IconFilename: "{app}\MacWinShare.ico"; Comment: "Show this PC's pairing code and fingerprint"
Name: "{group}\Status and devices";        Filename: "{app}\status.cmd"; IconFilename: "{app}\MacWinShare.ico"; Comment: "Show what is connected"
Name: "{group}\Restart {#AppDisplayName}"; Filename: "{app}\restart.cmd"; IconFilename: "{app}\MacWinShare.ico"; Comment: "Apply changed settings"
Name: "{group}\Diagnostics";               Filename: "{app}\doctor.cmd"; IconFilename: "{app}\MacWinShare.ico"; Comment: "Check the setup on this PC"
Name: "{group}\View log";                  Filename: "{app}\log.cmd"; IconFilename: "{app}\MacWinShare.ico"
Name: "{autodesktop}\{#AppDisplayName}";   Filename: "{app}\{#DaemonExe}"; Parameters: "start --quiet"; IconFilename: "{app}\MacWinShare.ico"; Tasks: desktopicon

[Run]
; --- firewall ------------------------------------------------------------
; Delete first so re-running setup refreshes rather than stacking duplicates.
; A missing rule makes netsh exit non-zero, which is expected and ignored.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#RuleTcp}"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#RuleUdp}"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#RuleTcp}"" dir=in action=allow protocol=TCP localport={#TcpPort} profile=private,domain enable=yes"; StatusMsg: "Allowing MacWinShare through the firewall..."; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#RuleUdp}"" dir=in action=allow protocol=UDP localport={#UdpPort} profile=private,domain enable=yes"; Flags: runhidden; Tasks: firewall

; --- pairing -------------------------------------------------------------
; runasoriginaluser so the config lands in the signed-in user's profile
; (~\.macwinshare) rather than the administrator's.
Filename: "{app}\{#CliExe}"; Parameters: "pair --from-file ""{app}\{#CodeFile}"""; StatusMsg: "Applying the pairing code..."; Flags: runhidden runasoriginaluser; Check: HasPairingCode

; --- autostart -----------------------------------------------------------
Filename: "{app}\{#CliExe}"; Parameters: "autostart install"; StatusMsg: "Enabling start at sign-in..."; Flags: runhidden runasoriginaluser; Tasks: autostart

; --- first launch --------------------------------------------------------
Filename: "{app}\{#DaemonExe}"; Parameters: "start --quiet"; Description: "Start {#AppName} now"; Flags: nowait postinstall skipifsilent runasoriginaluser
Filename: "{app}\pairing-code.cmd"; Description: "Show my pairing code"; Flags: postinstall skipifsilent unchecked runasoriginaluser

[UninstallRun]
; Stop the daemon before its files go away, or the uninstaller cannot delete them
; and leaves the folder behind.
;
; taskkill, not "mws stop": [UninstallRun] does not accept runasoriginaluser
; (only [Run] does), so anything here runs elevated and would look for the pid
; file under the administrator's profile rather than the signed-in user's -
; finding nothing and stopping nothing. Killing by image name does not care who
; owns the process. It exits non-zero when no process is running, which is the
; normal case and is ignored.
Filename: "{sys}\taskkill.exe"; Parameters: "/IM {#DaemonExe} /F"; Flags: runhidden; RunOnceId: "StopDaemon"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#RuleTcp}"""; Flags: runhidden; RunOnceId: "DropRuleTcp"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#RuleUdp}"""; Flags: runhidden; RunOnceId: "DropRuleUdp"

[InstallDelete]
; A previous install that failed part-way could have left the code behind.
Type: files; Name: "{app}\{#CodeFile}"

[UninstallDelete]
Type: files; Name: "{app}\{#CodeFile}"
; "mws autostart uninstall" cannot be run as the original user from
; [UninstallRun] either, so delete the per-user Startup entry directly. Worst
; case this misses and leaves a .vbs pointing at a removed executable, which
; starts nothing.
Type: files; Name: "{userstartup}\{#StartupVbs}"
; PyInstaller writes nothing here at runtime, but the folder is ours, so remove
; it rather than leaving an empty tree in Program Files. The user's config and
; log in ~\.macwinshare are deliberately kept: reinstalling should not lose the
; pairing code, and an uninstall should not delete received files.
Type: dirifempty; Name: "{app}"

[Code]
// Syntax notes, because both of these compile-fail a long way from the cause:
//
//   1. Comments here are Pascal, not Inno script. A leading ";" comments a line
//      out everywhere else in this file but is an error here, reported as
//      "Column 1: 'BEGIN' expected".
//   2. Brace comments are worse: they do not nest, and ANY "}" ends them - so a
//      comment mentioning an Inno constant such as {app} terminates at that
//      brace and the remaining prose is parsed as code. Everything below uses
//      "//" for exactly that reason.
//   3. Never start a line with "#". The preprocessor runs ahead of the Pascal
//      parser and reads any line whose first non-blank character is "#" as a
//      directive, so a wrapped "... + #13#10 +" continuation fails with
//      "Unknown preprocessor directive" and no directive in sight.

var
  PairPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  PairPage := CreateInputQueryPage(
    wpSelectTasks,
    'Pairing code',
    'Join this PC to your Mac and phone.',
    'Every device in the group shares one code. On the Mac, run "mws pair" and' + #13#10 +
    'copy what it prints; on Android, open MacWinShare and tap Pairing code.' + #13#10 + #13#10 +
    'Leave this blank to pair later from the Start Menu (Pairing code).');
  PairPage.Add('Pairing code:', False);
end;

// Trimmed and upper-cased, matching what the Mac and the Android app do before
// deriving the key - the generated alphabet has no lower-case members, so
// upper-casing can only fix a typo, never create one.
function NormalisedCode(): String;
begin
  Result := Uppercase(Trim(PairPage.Values[0]));
end;

function HasPairingCode(): Boolean;
begin
  Result := NormalisedCode() <> '';
end;

// A real code is 4 groups of 5 characters joined by dashes. Checked with plain
// string arithmetic rather than StringSplitEx, which only exists in newer Inno
// releases. Anything else is more likely a mis-paste than a deliberate choice,
// so say so - but let it through, because a future code format should not be
// blocked by an installer.
function LooksLikeCode(Code: String): Boolean;
begin
  Result := (Length(Code) = 23) and
            (Code[6] = '-') and (Code[12] = '-') and (Code[18] = '-');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Code: String;
begin
  Result := True;
  if CurPageID <> PairPage.ID then
    Exit;

  Code := NormalisedCode();
  if Code = '' then
  begin
    Result := MsgBox(
      'No pairing code entered.' + #13#10#13#10 +
      'This PC will install but stay unpaired, so nothing will sync yet.' + #13#10 +
      'You can pair later from the Start Menu.' + #13#10#13#10 +
      'Continue without a code?',
      mbConfirmation, MB_YESNO) = IDYES;
    Exit;
  end;

  if not LooksLikeCode(Code) then
    Result := MsgBox(
      'That does not look like a MacWinShare pairing code.' + #13#10#13#10 +
      'Codes look like ABCDE-FGHJK-LMNPQ-RSTUV - four groups of five.' + #13#10#13#10 +
      'Use it anyway?',
      mbConfirmation, MB_YESNO) = IDYES;
end;

function CodeFilePath(): String;
begin
  Result := ExpandConstant('{app}\{#CodeFile}');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  // ssPostInstall runs after the files are in place but before the [Run]
  // entries, which is the only window where the app directory exists and
  // mws.exe has not yet been asked to read this. Writing it at ssInstall would
  // fail, because that directory is created during the copy phase which is
  // still ahead of us there.
  //
  // It goes in the app directory rather than the temp one because the pairing
  // run is runasoriginaluser, and an elevated installer's temp folder is not
  // reliably readable by that account. Program Files is not writable by a
  // standard user, and mws.exe deletes the file as it reads it.
  if (CurStep = ssPostInstall) and HasPairingCode() then
    SaveStringToFile(CodeFilePath(), NormalisedCode(), False);

  // Belt and braces: if mws.exe never ran, or failed, the code must not be left
  // behind on disk. ssDone is after every [Run] entry, postinstall included.
  if CurStep = ssDone then
    if FileExists(CodeFilePath()) then
      DeleteFile(CodeFilePath());
end;

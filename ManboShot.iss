[Setup]
#ifdef TestBuild
AppId=ManboShot.InstallationTest
AppName=ManboShot Installation Test
#else
AppId=ManboShot.Desktop
AppName=ManboShot
AppMutex=Local\ManboShot_SingleInstance_Mutex
#endif
AppVersion={#Version}
AppPublisher=ManboShot
AppPublisherURL=https://github.com/Bob1837639921/MaoboShot
AppUpdatesURL=https://github.com/Bob1837639921/MaoboShot/releases
VersionInfoVersion={#Version}.0
VersionInfoProductName=ManboShot
VersionInfoDescription=ManboShot 安装程序
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\ManboShot
; 保留目录选择页，使用 Inno Setup 自动预填的原安装路径。
DisableDirPage=no
AlwaysShowDirOnReadyPage=yes
DisableProgramGroupPage=yes
DirExistsWarning=no
UsePreviousAppDir=yes
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\ManboShot.exe
OutputDir={#Output}
#ifdef DeltaFrom
OutputBaseFilename=ManboShot-Delta-{#DeltaFrom}-{#Version}
#else
OutputBaseFilename=ManboShot-Setup-{#Version}
#endif
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern dynamic
DisableWelcomePage=no
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
WelcomeLabel2=即将安装 ManboShot {#Version}，支持截图翻译、实时字幕和划词翻译。%n%n安装前请先从系统托盘退出正在运行的 ManboShot。升级将保留个人设置。
SetupAppRunningError=ManboShot 仍在运行。请右键单击系统托盘中的 ManboShot 图标，选择“退出”，然后重试。
UninstallAppRunningError=请先从系统托盘退出 ManboShot，然后重试卸载。

[Files]
Source: "{#Bundle}\ManboShot.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Bundle}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist

#ifndef TestBuild
[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式"
Name: "startup"; Description: "登录 Windows 时启动 ManboShot"; GroupDescription: "启动选项"; Flags: unchecked; Check: not AlreadyStarts

[Icons]
Name: "{userprograms}\ManboShot"; Filename: "{app}\ManboShot.exe"; Parameters: "--no-admin"; WorkingDir: "{app}"; AppUserModelID: "ManboShot.Desktop"
Name: "{userdesktop}\ManboShot"; Filename: "{app}\ManboShot.exe"; Parameters: "--no-admin"; WorkingDir: "{app}"; Tasks: desktopicon; AppUserModelID: "ManboShot.Desktop"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ManboShot"; ValueData: """{app}\ManboShot.exe"" --no-admin"; Tasks: startup
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ManboShot"; ValueData: """{app}\ManboShot.exe"" --no-admin"; Check: AlreadyStarts

[Run]
Filename: "{app}\ManboShot.exe"; Parameters: "--no-admin"; WorkingDir: "{app}"; Description: "启动 ManboShot"; Flags: nowait postinstall skipifsilent

Filename: "{app}\ManboShot.exe"; Parameters: "--no-admin"; WorkingDir: "{app}"; Flags: nowait; Check: RestartAfterUpdate

#endif

[Code]
procedure InitializeWizard;
var
  Location: String;
begin
  if RegQueryStringValue(HKCU,
#ifdef TestBuild
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.InstallationTest_is1',
#else
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.Desktop_is1',
#endif
    'InstallLocation', Location) and (Location <> '') then begin
    Location := RemoveBackslashUnlessRoot(Location);
    if FileExists(AddBackslash(Location) + 'ManboShot.exe') then begin
      if CompareText(RemoveBackslashUnlessRoot(WizardForm.DirEdit.Text), Location) = 0 then
        WizardForm.SelectDirLabel.Caption := '已检测到现有安装，保留下方路径将覆盖升级。';
    end;
  end;
end;

#ifndef TestBuild
function RestartAfterUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:MANBOUPDATE|0}') = '1') and (ExpandConstant('{param:WATCHED|0}') <> '1');
end;

#ifdef DeltaFrom
function CheckDeltaBase: Boolean;
var
  Ver: String;
begin
  Result := WizardSilent and (ExpandConstant('{param:MANBOUPDATE|0}') = '1') and
    RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\ManboShot.Desktop_is1', 'DisplayVersion', Ver) and
    (Ver = '{#DeltaFrom}');
end;
#endif

function InitializeSetup: Boolean;
var
  Attempt: Integer;
begin
  Result := True;
#ifdef DeltaFrom
  Result := CheckDeltaBase;
  if not Result then begin
    MsgBox('此补丁只适用于匹配的已安装版本，请使用完整安装包。', mbError, MB_OK);
    Exit;
  end;
#endif
  if WizardSilent then
    for Attempt := 1 to 100 do begin
      if not CheckForMutexes('Local\ManboShot_SingleInstance_Mutex') then
        Break;
      Sleep(100);
    end;
end;

function AlreadyStarts: Boolean;
begin
  Result := RegValueExists(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ManboShot');
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Command: String;
begin
  if (Step = usUninstall) and RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ManboShot', Command) then
    if Pos(Lowercase(ExpandConstant('{app}\ManboShot.exe')), Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'ManboShot');
end;
#endif

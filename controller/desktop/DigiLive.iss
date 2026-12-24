; 使用 build_installer.py 生成仅含白名单文件的 Payload。
[Setup]
AppId={{A6B02B27-5439-4B07-88AF-AF5449F10CF4}
AppName=DigiLive 数字人工作台
VersionInfoProductName=DigiLive 数字人工作台
AppVersion={#BuildVersion}
VersionInfoVersion={#BuildVersion}
VersionInfoDescription=DigiLive 数字人工作台安装程序
AppPublisher=DigiLive
DefaultDirName={localappdata}\Programs\DigiLiveStudio
DefaultGroupName=DigiLive 数字人工作台
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.17763
OutputBaseFilename=DigiLive-Setup-{#BuildVersion}-x64
SetupIconFile=DigiLive.ico
UninstallDisplayIcon={app}\DigiLive.exe
UninstallDisplayName=DigiLive 数字人工作台
WizardStyle=modern dynamic
ShowLanguageDialog=no
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
UsePreviousTasks=yes
AllowNoIcons=yes
CloseApplications=no
RestartApplications=no
AppMutex=Local\DigiLive.Studio.Installed.Running
SetupMutex=Local\DigiLive.Studio.Installer
Compression=lzma2/normal
SolidCompression=yes
LZMANumBlockThreads=3
ExtraDiskSpaceRequired=536870912
ChangesAssociations=no
ChangesEnvironment=no
ShowTasksTreeLines=no

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
WelcomeLabel1=安装 DigiLive 数字人工作台
WelcomeLabel2=此版本带有数字人引擎、四套形象、语音组件和内置视频号助手。首次启动使用 model_1206。%n%n请选择独立的安装目录。缺少 WebView2 时，向导会用随包的微软离线组件补装。%n%n安装不会启动推流。请在正式使用前核对商品资料、虚拟摄像头和音频输入。
FinishedHeadingLabel=DigiLive 已安装
FinishedLabel=从「DigiLive 数字人工作台」启动。需要模型回答时，先在「声音与大模型」中填写接口，再登录内置视频号助手。%n%n新安装不会带入原电脑的密钥、登录状态或聊天记录。请先退出旧工作台再启动安装版。
ConfirmUninstall=是否卸载 %1？%n%n将删除程序和随附模型，保留本机设置、登录目录及您生成的数据。卸载不会结束视频号伴侣的推流。

[Tasks]
Name: "desktopicon"; Description: "创建工作台和一键退出的桌面快捷方式"; GroupDescription: "桌面入口"

[Files]
Source: "{#WebRuntime}"; Flags: dontcopy nocompression
#include Payload

[Icons]
Name: "{group}\DigiLive 数字人工作台"; Filename: "{app}\DigiLive.exe"; WorkingDir: "{app}"; Comment: "启动或恢复数字人工作台"
Name: "{group}\DigiLive 退出工作台"; Filename: "{app}\DigiLive.exe"; Parameters: "--stop"; WorkingDir: "{app}"; IconFilename: "{app}\Exit.ico"; Comment: "保存草稿并退出安装版工作台和它启动的引擎"
Name: "{group}\首次使用指南"; Filename: "{app}\首次使用.txt"
Name: "{userdesktop}\DigiLive 数字人工作台"; Filename: "{app}\DigiLive.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Comment: "启动或恢复数字人工作台"
Name: "{userdesktop}\DigiLive 退出工作台"; Filename: "{app}\DigiLive.exe"; Parameters: "--stop"; WorkingDir: "{app}"; IconFilename: "{app}\Exit.ico"; Tasks: desktopicon; Comment: "保存草稿并退出安装版工作台和它启动的引擎"

[Run]
Filename: "{app}\DigiLive.exe"; WorkingDir: "{app}"; Description: "启动 DigiLive 数字人工作台"; Flags: nowait postinstall skipifsilent unchecked
Filename: "{app}\首次使用.txt"; Description: "查看首次使用指南"; Flags: shellexec nowait postinstall skipifsilent unchecked

[Code]
const
  EdgeClient = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasRuntime(Root: Integer): Boolean;
var Version: String;
begin
  Result := RegQueryStringValue(Root, EdgeClient, 'pv', Version) and
            (Version <> '') and (Version <> '0.0.0.0');
end;

function CheckDirectory: String;
var
  Target: String;
  Info: TFindRec;
begin
  Result := '';
  Target := AddBackslash(ExpandConstant('{app}'));
  if (Length(Target) > 94) or (Pos(';', Target) > 0) then begin
    Result := '安装目录过长或含分号。请选择较短的本地目录，推荐使用默认路径。';
    exit;
  end;
  if FileExists(Target + 'DigiLive.install') or
     FileExists(Target + 'controller\data\DigiLive.profile') then exit;
  if FindFirst(Target + '*', Info) then begin
    try
      repeat
        if (Info.Name <> '.') and (Info.Name <> '..') then begin
          Result := '此目录已有其他文件。请另选空目录，保留旧版工作台及个人资料。';
          exit;
        end;
      until not FindNext(Info);
    finally
      FindClose(Info);
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  Result := CheckDirectory;
  if Result <> '' then exit;
  if not IsDotNetInstalled(net48, 0) then begin
    Result := '需要 Microsoft .NET Framework 4.8 或更高版本。请完成 Windows 更新后再安装。';
    exit;
  end;
  if HasRuntime(HKLM32) or HasRuntime(HKCU) then begin
    Log('Existing WebView2 Runtime detected.');
    exit;
  end;
  ExtractTemporaryFile('MicrosoftEdgeWebView2RuntimeInstallerX64.exe');
  if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe'),
              '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Code)
     or not (HasRuntime(HKLM32) or HasRuntime(HKCU)) then
    Result := 'WebView2 安装未完成。请通过微软官方安装程序修复 WebView2 Runtime 后重试。';
end;

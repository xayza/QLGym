; Inno Setup 6 script: cài per-user không cần admin, hiện trong
; Control Panel > Programs and Features và Settings > Apps.
; AppId cố định: cập nhật cài đè không tạo mục trùng.
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "Club Gym Bắc Cường (QLGym)"
#define MyAppPublisher "QLGym"
#define MyAppExeName "QLGym.exe"

[Setup]
AppId={{8F3B2A41-6C7D-4E9A-B512-51AB00000001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
DefaultDirName={localappdata}\Programs\QLGym
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=QLGym-Setup
Compression=lzma
SolidCompression=yes
WizardStyle=modern
; Gỡ cài đặt mặc định GIỮ dữ liệu ở %APPDATA%\QLGym (hỏi ở [Code]).

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng ngoài Desktop"; GroupDescription: "Biểu tượng:"

[Files]
Source: "..\dist\QLGym\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Mở {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep = usUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\QLGym');
    if DirExists(DataDir) then
    begin
      { Mặc định giữ dữ liệu: chỉ xóa khi khách chọn rõ Yes. }
      if MsgBox('Xóa luôn dữ liệu phòng tập (hội viên, hóa đơn) trong ' +
          DataDir + '? Chọn No để GIỮ dữ liệu khi cài lại/cập nhật.',
          mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;

; Instalador do VIGIL.AI para Windows 10/11 (64 bits).
; Gere com .\scripts\build-release.ps1 --name <versão>; o script passa:
;   /DAppVersion  /DNumericVersion  /DSourceDir  /DOutputDir  /DOutputName
;
; Programa: {app} (Arquivos de Programas), substituído a cada atualização.
; Dados: pasta escolhida na instalação (padrão C:\ProgramData\VIGIL.AI), com
; configuração, gravações, filas e logs; nunca substituída por uma atualização.
; Serviços: VigilAICore (núcleo) e VigilAIConfig (painel e receptor RTMP),
; registrados pelo WinSW com início automático e reinício em caso de falha.
;
; Parâmetros de linha de comando:
;   Instalação:    /DATADIR="D:\VIGIL.AI"  (com /SILENT ou /VERYSILENT)
;   Desinstalação: /PURGE apaga também os dados, sem perguntar.

#ifndef AppVersion
  #error Gere o instalador com .\scripts\build-release.ps1 --name <versão>.
#endif

#define CoreService "VigilAICore"
#define ConfigService "VigilAIConfig"
#define PanelUrl "http://127.0.0.1:8765"
#define RtmpRule "VIGIL.AI RTMP"

[Setup]
AppId={{8F3B6C2E-5A1D-4E7B-9C40-2D6E1A7B9F13}
AppName=VIGIL.AI
AppVersion={#AppVersion}
AppVerName=VIGIL.AI {#AppVersion}
AppPublisher=VIGIL.AI
VersionInfoVersion={#NumericVersion}
VersionInfoProductVersion={#NumericVersion}
DefaultDirName={autopf}\VIGIL.AI
DisableProgramGroupPage=yes
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
; Compressão normal em vários núcleos: a máxima levava mais de 11 minutos
; para cerca de 1,5 GB, com ganho pequeno de tamanho.
Compression=lzma2/normal
LZMANumBlockThreads=4
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
MinVersion=10.0
UninstallDisplayName=VIGIL.AI
UninstallDisplayIcon={app}\configurator\VigilAI-Config.exe
WizardStyle=modern
CloseApplications=no
SetupLogging=yes
ShowLanguageDialog=no

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho do painel na área de trabalho"
Name: "firewall"; Description: "Liberar a porta 1935 no firewall para câmeras que publicam RTMP"; Flags: unchecked

[Dirs]
Name: "{code:DataDir}"; Flags: uninsneveruninstall
Name: "{code:DataDir}\config"; Flags: uninsneveruninstall
Name: "{code:DataDir}\logs\services"; Flags: uninsneveruninstall

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\templates\config.template.yaml"; DestDir: "{code:DataDir}\config"; Flags: ignoreversion uninsneveruninstall

[Registry]
Root: HKLM; Subkey: "Software\VIGIL.AI"; ValueType: string; ValueName: "DataDir"; ValueData: "{code:DataDir}"; Flags: uninsdeletekey

[Icons]
Name: "{autoprograms}\VIGIL.AI\Painel do VIGIL.AI"; Filename: "{#PanelUrl}"
Name: "{autoprograms}\VIGIL.AI\Manual do VIGIL.AI"; Filename: "{app}\LEIA-ME.txt"
Name: "{autoprograms}\VIGIL.AI\Notas da versão"; Filename: "{app}\NOTAS-DA-VERSAO.txt"
Name: "{autoprograms}\VIGIL.AI\Pasta de dados do VIGIL.AI"; Filename: "{code:DataDir}"
Name: "{autoprograms}\VIGIL.AI\Desinstalar o VIGIL.AI"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Painel do VIGIL.AI"; Filename: "{#PanelUrl}"; Tasks: desktopicon

[Run]
Filename: "{#PanelUrl}"; Description: "Abrir o painel do VIGIL.AI"; Flags: postinstall shellexec nowait skipifsilent
Filename: "{app}\LEIA-ME.txt"; Description: "Abrir o manual"; Flags: postinstall shellexec nowait skipifsilent unchecked

[UninstallDelete]
Type: files; Name: "{app}\data-dir.txt"
Type: files; Name: "{app}\services\*.xml"
Type: filesandordirs; Name: "{app}\services\*.wrapper.log"

[Code]
var
  DataDirPage: TInputDirWizardPage;
  UninstallDataDir: String;
  PurgeData: Boolean;

function CommandValue(const Name: String): String;
var
  I: Integer;
  Prefix: String;
begin
  Result := '';
  Prefix := '/' + Name + '=';
  for I := 1 to ParamCount do
    if CompareText(Copy(ParamStr(I), 1, Length(Prefix)), Prefix) = 0 then
      Result := RemoveQuotes(Copy(ParamStr(I), Length(Prefix) + 1, MaxInt));
end;

function HasSwitch(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/' + Name) = 0 then
      Result := True;
end;

function RunHidden(const FileName, Params: String): Integer;
begin
  if not Exec(FileName, Params, '', SW_HIDE, ewWaitUntilTerminated, Result) then
    Result := -1;
end;

function ServiceExists(const Name: String): Boolean;
begin
  Result := RunHidden(ExpandConstant('{sys}\sc.exe'), 'query ' + Name) = 0;
end;

function Wrapper(const Name: String): String;
begin
  Result := ExpandConstant('{app}\services\' + Name + '.exe');
end;

procedure StopService(const Name: String);
begin
  if ServiceExists(Name) and FileExists(Wrapper(Name)) then
    RunHidden(Wrapper(Name), 'stop');
end;

function XmlText(const Value: String): String;
begin
  Result := Value;
  StringChangeEx(Result, '&', '&amp;', True);
  StringChangeEx(Result, '<', '&lt;', True);
  StringChangeEx(Result, '>', '&gt;', True);
end;

function DataDir(Param: String): String;
begin
  Result := RemoveBackslashUnlessRoot(DataDirPage.Values[0]);
end;

procedure WriteServiceXml(const Name, Title, Description, Folder, Exe: String);
var
  Lines: TArrayOfString;
begin
  SetArrayLength(Lines, 19);
  Lines[0] := '<service>';
  Lines[1] := '  <id>' + Name + '</id>';
  Lines[2] := '  <name>' + XmlText(Title) + '</name>';
  Lines[3] := '  <description>' + XmlText(Description) + '</description>';
  Lines[4] := '  <executable>' + XmlText(ExpandConstant('{app}\') + Folder + '\' + Exe) + '</executable>';
  Lines[5] := '  <workingdirectory>' + XmlText(ExpandConstant('{app}\') + Folder) + '</workingdirectory>';
  Lines[6] := '  <startmode>Automatic</startmode>';
  Lines[7] := '  <onfailure action="restart" delay="10 sec"/>';
  Lines[8] := '  <onfailure action="restart" delay="30 sec"/>';
  Lines[9] := '  <onfailure action="restart" delay="60 sec"/>';
  Lines[10] := '  <resetfailure>1 hour</resetfailure>';
  Lines[11] := '  <stoptimeout>15 sec</stoptimeout>';
  Lines[12] := '  <logpath>' + XmlText(DataDir('') + '\logs\services') + '</logpath>';
  Lines[13] := '  <log mode="roll-by-size">';
  Lines[14] := '    <sizeThreshold>10240</sizeThreshold>';
  Lines[15] := '    <keepFiles>5</keepFiles>';
  Lines[16] := '  </log>';
  Lines[17] := '  <env name="VIGILAI_DATA_DIR" value="' + XmlText(DataDir('')) + '"/>';
  Lines[18] := '</service>';
  SaveStringsToUTF8File(ExpandConstant('{app}\services\' + Name + '.xml'), Lines, False);
end;

procedure WriteEnvironmentTemplate;
var
  Path: String;
  Lines: TArrayOfString;
begin
  Path := DataDir('') + '\config\vigilai.env';
  if FileExists(Path) then
    Exit;
  SetArrayLength(Lines, 9);
  Lines[0] := '# Variáveis lidas pelos serviços do VIGIL.AI (uma por linha, NOME=valor).';
  Lines[1] := '# Reinicie os serviços depois de alterar. Variáveis do sistema têm prioridade.';
  Lines[2] := '#';
  Lines[3] := '# Bot compartilhado (fornecido pelo operador):';
  Lines[4] := '# VIGILAI_HUB_URL=https://...';
  Lines[5] := '# VIGILAI_HUB_INSTALLATION_ID=...';
  Lines[6] := '# VIGILAI_HUB_INSTALLATION_KEY=...';
  Lines[7] := '# Modo anterior, um bot por instalação:';
  Lines[8] := '# VIGILAI_TELEGRAM_BOT_TOKEN=...';
  SaveStringsToUTF8File(Path, Lines, False);
end;

procedure ProtectDataDir;
begin
  { Gravações são dados pessoais e vigilai.env guarda credenciais:
    somente o sistema (serviços) e administradores acessam a pasta. }
  RunHidden(ExpandConstant('{sys}\icacls.exe'), '"' + DataDir('') +
    '" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F /grant:r *S-1-5-32-544:(OI)(CI)F');
end;

procedure InstallAndStart(const Name: String);
begin
  if not ServiceExists(Name) then
    RunHidden(Wrapper(Name), 'install');
  RunHidden(Wrapper(Name), 'start');
end;

procedure ConfigureFirewall;
var
  NetSh: String;
begin
  NetSh := ExpandConstant('{sys}\netsh.exe');
  RunHidden(NetSh, 'advfirewall firewall delete rule name="{#RtmpRule}"');
  if WizardIsTaskSelected('firewall') then
    RunHidden(NetSh, 'advfirewall firewall add rule name="{#RtmpRule}" dir=in action=allow protocol=TCP localport=1935 program="' +
      ExpandConstant('{app}\configurator\mediamtx.exe') + '" enable=yes');
end;

procedure InitializeWizard;
var
  Default: String;
begin
  Default := CommandValue('DATADIR');
  if Default = '' then
    if not RegQueryStringValue(HKLM, 'Software\VIGIL.AI', 'DataDir', Default) then
      Default := '';
  if Default = '' then
    Default := ExpandConstant('{commonappdata}\VIGIL.AI');
  DataDirPage := CreateInputDirPage(wpSelectDir, 'Pasta de dados',
    'Onde guardar a configuração, as gravações e os logs?',
    'Esta pasta é mantida nas atualizações. Escolha um disco com espaço para as gravações. ' +
    'Em uma atualização, mantenha a mesma pasta para preservar câmeras, áreas e o vínculo do Telegram.',
    False, '');
  DataDirPage.Add('');
  DataDirPage.Values[0] := Default;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Chosen, App: String;
begin
  Result := True;
  if (DataDirPage <> nil) and (CurPageID = DataDirPage.ID) then
  begin
    Chosen := Lowercase(AddBackslash(DataDir('')));
    App := Lowercase(AddBackslash(ExpandConstant('{app}')));
    if Length(DataDir('')) <= 3 then
    begin
      MsgBox('Escolha uma pasta, não a raiz de um disco.', mbError, MB_OK);
      Result := False;
    end
    else if Copy(Chosen, 1, Length(App)) = App then
    begin
      MsgBox('A pasta de dados não pode ficar dentro da pasta do programa, que é substituída nas atualizações.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  { Atualização: para os serviços para liberar os arquivos do programa. }
  StopService('{#CoreService}');
  StopService('{#ConfigService}');
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Marker: TArrayOfString;
begin
  if CurStep <> ssPostInstall then
    Exit;
  SetArrayLength(Marker, 1);
  Marker[0] := DataDir('');
  SaveStringsToUTF8File(ExpandConstant('{app}\data-dir.txt'), Marker, False);
  WriteEnvironmentTemplate;
  ProtectDataDir;
  WriteServiceXml('{#ConfigService}', 'VIGIL.AI Painel',
    'Painel de configuração e revisão do VIGIL.AI ({#PanelUrl}) e receptor RTMP.',
    'configurator', 'VigilAI-Config.exe');
  WriteServiceXml('{#CoreService}', 'VIGIL.AI Núcleo',
    'Captura, análise e gravação das câmeras do VIGIL.AI.', 'core', 'VigilAI-Core.exe');
  ConfigureFirewall;
  InstallAndStart('{#ConfigService}');
  InstallAndStart('{#CoreService}');
end;

function InitializeUninstall: Boolean;
begin
  if not RegQueryStringValue(HKLM, 'Software\VIGIL.AI', 'DataDir', UninstallDataDir) then
    UninstallDataDir := '';
  PurgeData := HasSwitch('PURGE');
  if (not PurgeData) and (not UninstallSilent) and (UninstallDataDir <> '') then
    PurgeData := MsgBox('Apagar também a configuração, as gravações e os logs em:' + #13#10 +
      UninstallDataDir + #13#10#13#10 +
      'Escolha Não para manter os dados e reinstalar ou atualizar depois.' + #13#10 +
      'Escolha Sim quando o equipamento sair do cliente: as gravações são dados pessoais.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  Result := True;
end;

procedure RemoveDataDir;
begin
  { Apaga somente o que o VIGIL.AI cria, caso a pasta escolhida tenha outros arquivos. }
  if Length(UninstallDataDir) <= 3 then
    Exit;
  DelTree(UninstallDataDir + '\config', True, True, True);
  DelTree(UninstallDataDir + '\events', True, True, True);
  DelTree(UninstallDataDir + '\logs', True, True, True);
  DelTree(UninstallDataDir + '\state', True, True, True);
  DelTree(UninstallDataDir + '\runtime_previews', True, True, True);
  DeleteFile(UninstallDataDir + '\runtime_status.json');
  DeleteFile(UninstallDataDir + '\runtime_display.json');
  RemoveDir(UninstallDataDir);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopService('{#CoreService}');
    StopService('{#ConfigService}');
    if FileExists(Wrapper('{#CoreService}')) then
      RunHidden(Wrapper('{#CoreService}'), 'uninstall');
    if FileExists(Wrapper('{#ConfigService}')) then
      RunHidden(Wrapper('{#ConfigService}'), 'uninstall');
    RunHidden(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall delete rule name="{#RtmpRule}"');
  end;
  if (CurUninstallStep = usPostUninstall) and PurgeData then
    RemoveDataDir;
end;

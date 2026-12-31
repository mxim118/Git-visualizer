; Build git_visualizer.spec with x64 Python before compiling this script.
; ISCC.exe --define=AppVersion=1.1.0 installer\GitVisualizer.iss

#ifndef AppVersion
  #error Pass the release version to ISCC with --define=AppVersion=<version>.
#endif

#define AppName "Git Visualizer"
#define AppExe "GitVisualizer.exe"
#define BuildDir SourcePath + "..\dist\GitVisualizer"

#if !FileExists(BuildDir + "\" + AppExe) || !DirExists(BuildDir + "\_internal")
  #error Build the complete PyInstaller onedir distribution in dist\GitVisualizer first.
#endif

[Setup]
AppId={{BA28E470-601F-4F34-AD07-F2637DBD66D5}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\GitVisualizer
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=..\src\git_visualizer\assets\GitVisualizer.ico
OutputDir=..\dist
OutputBaseFilename=GitVisualizer-Setup-{#AppVersion}-x64
Compression=lzma2
SolidCompression=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Files]
Source: "{#BuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[CustomMessages]
english.CreateStartMenuShortcut=Create a &Start menu shortcut
russian.CreateStartMenuShortcut=Создать ярлык в меню «&Пуск»

[Tasks]
Name: "startmenuicon"; Description: "{cm:CreateStartMenuShortcut}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: startmenuicon
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

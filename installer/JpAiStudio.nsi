Unicode true
RequestExecutionLevel user
Name "JpAi Studio"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\JpAi Studio"
InstallDirRegKey HKCU "Software\JpAiStudio" "InstallDir"

!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "${SOURCE_ICO}"
!define MUI_WELCOMEPAGE_TITLE "JpAi 字幕工坊"
!define MUI_WELCOMEPAGE_TEXT "安装后即可生成中文字幕。$\r$\n$\r$\n下一步可选择程序安装位置与依赖存储位置。"
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE DirectoryLeave
!insertmacro MUI_PAGE_DIRECTORY
Page custom DependenciesPage DependenciesLeave
!insertmacro MUI_PAGE_INSTFILES

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Var DependenciesDir
Var DependenciesEdit

Function .onInit
  ReadEnvStr $0 "JPAI_DEPS_DIR"
  StrCpy $DependenciesDir $0
  StrCmp $DependenciesDir "" 0 InitDone
  StrCpy $DependenciesDir "$INSTDIR\dependencies"
InitDone:
FunctionEnd

Function DirectoryLeave
  StrCmp $DependenciesDir "" 0 Done
  StrCpy $DependenciesDir "$INSTDIR\dependencies"
Done:
FunctionEnd

Function DependenciesPage
  !insertmacro MUI_HEADER_TEXT "依赖位置" "Whisper 引擎与识别模型默认保存在安装目录下，可自定义。"
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0 100% 28u "依赖存储目录（其下使用 engines 与 models 子目录）"
  Pop $0
  ${NSD_CreateText} 0 34u 79% 14u "$DependenciesDir"
  Pop $DependenciesEdit
  ${NSD_CreateBrowseButton} 81% 33u 19% 15u "浏览..."
  Pop $0
  ${NSD_OnClick} $0 BrowseDependencies
  nsDialogs::Show
FunctionEnd

Function BrowseDependencies
  ${NSD_GetText} $DependenciesEdit $DependenciesDir
  nsDialogs::SelectFolderDialog "选择依赖存储目录" "$DependenciesDir"
  Pop $0
  ${If} $0 != "error"
    StrCpy $DependenciesDir $0
    ${NSD_SetText} $DependenciesEdit "$DependenciesDir"
  ${EndIf}
FunctionEnd

Function DependenciesLeave
  ${NSD_GetText} $DependenciesEdit $DependenciesDir
  StrCmp $DependenciesDir "" 0 Done
  StrCpy $DependenciesDir "$INSTDIR\dependencies"
Done:
FunctionEnd

Section "JpAi Studio"
  SetOutPath "$INSTDIR"
  File "${SOURCE_EXE}"
  FileOpen $0 "$INSTDIR\paths.ini" w
  FileWriteUTF16LE /BOM $0 "engine_dir=$DependenciesDir\engines\Faster-Whisper-XXL$\r$\n"
  FileWriteUTF16LE $0 "models_dir=$DependenciesDir\models$\r$\n"
  FileClose $0
  WriteRegStr HKCU "Software\JpAiStudio" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "Software\JpAiStudio" "DependenciesDir" "$DependenciesDir"
  CreateDirectory "$SMPROGRAMS\JpAi Studio"
  CreateShortCut "$SMPROGRAMS\JpAi Studio\JpAi Studio.lnk" "$INSTDIR\JpAiStudio.exe" "" "$INSTDIR\JpAiStudio.exe" 0
  CreateShortCut "$DESKTOP\JpAi Studio.lnk" "$INSTDIR\JpAiStudio.exe"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "DisplayName" "JpAi Studio"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "Publisher" "locolocoer"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "UninstallString" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio" "DisplayIcon" "$INSTDIR\JpAiStudio.exe"
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\JpAi Studio\JpAi Studio.lnk"
  RMDir "$SMPROGRAMS\JpAi Studio"
  Delete "$DESKTOP\JpAi Studio.lnk"
  Delete "$INSTDIR\JpAiStudio.exe"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\JpAiStudio"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio"
SectionEnd

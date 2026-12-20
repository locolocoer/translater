Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
Name "JpAi Studio"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\JpAi Studio"
InstallDirRegKey HKCU "Software\JpAiStudio" "InstallDir"

!include "MUI2.nsh"

!define MUI_ABORTWARNING
!define MUI_ICON "${SOURCE_ICO}"
!define MUI_WELCOMEPAGE_TITLE "JpAi 字幕工坊"
!define MUI_WELCOMEPAGE_TEXT "选择程序安装位置后开始安装。$\r$\n$\r$\nWhisper 引擎与模型默认放在安装目录下的 engine 和 model 文件夹，可在软件设置中修改。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Section "JpAi Studio"
  SetOutPath "$INSTDIR"
  File "${SOURCE_EXE}"
  ; Experimental native Rust engine payloads. They are not required by the default built-in engine.
  SetOutPath "$INSTDIR\native"
  File /r "${SOURCE_NATIVE}\*.*"
  SetOutPath "$INSTDIR"
  FileOpen $0 "$INSTDIR\paths.ini" w
  FileWriteUTF16LE /BOM $0 "engine_dir=$INSTDIR\engine$\r$\n"
  FileWriteUTF16LE $0 "models_dir=$INSTDIR\model$\r$\n"
  FileClose $0
  WriteRegStr HKCU "Software\JpAiStudio" "InstallDir" "$INSTDIR"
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
  Delete "$INSTDIR\native\frcrn_traced.pt"
  Delete "$INSTDIR\native\jpai-native-runner.exe"
  Delete "$INSTDIR\native\jpai-silero-helper.exe"
  RMDir "$INSTDIR\native"
  Delete "$INSTDIR\paths.ini"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\JpAiStudio"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\JpAiStudio"
SectionEnd

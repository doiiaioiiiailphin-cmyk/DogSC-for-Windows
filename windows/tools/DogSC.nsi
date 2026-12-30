; Compiled by installer.py from the clean x64 application tree.
Unicode true
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor /FINAL zlib
CRCCheck force
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"

!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\DogSC.Windows"
!define PROJECT "https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows"
Name "DogSC"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\DogSC"
InstallDirRegKey HKCU "${UNKEY}" "InstallLocation"
VIProductVersion "${VERSION}.${BUILD}"
VIAddVersionKey "ProductName" "DogSC"
VIAddVersionKey "FileDescription" "DogSC for Windows Setup"
VIAddVersionKey "FileVersion" "${VERSION}.${BUILD}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "DogSC contributors"

!define MUI_ICON "${APPICON}"
!define MUI_UNICON "${APPICON}"
!define MUI_ABORTWARNING
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE CheckDestination
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\DogSC.exe"
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "$(DesktopLink)"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION DesktopShortcut
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

LangString DesktopLink ${LANG_SIMPCHINESE} "创建桌面快捷方式"
LangString DesktopLink ${LANG_ENGLISH} "Create a desktop shortcut"
LangString Needs64 ${LANG_SIMPCHINESE} "请在 64 位 Windows 上安装 DogSC。"
LangString Needs64 ${LANG_ENGLISH} "DogSC requires 64-bit Windows."
LangString ChooseEmpty ${LANG_SIMPCHINESE} "该文件夹中已有其他文件。请选择一个空文件夹。"
LangString ChooseEmpty ${LANG_ENGLISH} "This folder contains other files. Please select an empty folder."
LangString CloseApp ${LANG_SIMPCHINESE} "请先退出 DogSC，然后重试。"
LangString CloseApp ${LANG_ENGLISH} "Please quit DogSC and try again."

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "$(Needs64)" /SD IDOK
    Abort
  ${EndIf}
  SetShellVarContext current
  ; Keep an existing installation and an explicit /D path. On a small
  ; system drive, offer the installer's local drive if it has room.
  ReadRegStr $0 HKCU "${UNKEY}" "InstallLocation"
  ${If} $0 == ""
  ${AndIf} $INSTDIR == "$LOCALAPPDATA\Programs\DogSC"
    System::Call 'kernel32::GetDiskFreeSpaceExW(w "$LOCALAPPDATA", *l .r1, p 0, p 0) i .r0'
    ${If} $0 <> 0
      System::Int64Op $1 / 1024
      Pop $1
      ${If} $1 < ${SIZE_KB}
        ${GetRoot} "$EXEDIR" $2
        System::Call 'kernel32::GetDriveTypeW(w "$2\") i .r0'
        ${If} $0 == 3
          System::Call 'kernel32::GetDiskFreeSpaceExW(w "$EXEDIR", *l .r1, p 0, p 0) i .r0'
          System::Int64Op $1 / 1024
          Pop $1
          ${If} $0 <> 0
          ${AndIf} $1 > ${SIZE_KB}
            StrCpy $INSTDIR "$EXEDIR\DogSC"
          ${EndIf}
        ${EndIf}
      ${EndIf}
    ${EndIf}
  ${EndIf}
FunctionEnd

Function CheckDestination
  ReadRegStr $0 HKCU "${UNKEY}" "InstallLocation"
  ${If} $0 == $INSTDIR
  ${AndIf} ${FileExists} "$INSTDIR\Uninstall.exe"
    Return
  ${EndIf}
  FindFirst $0 $1 "$INSTDIR\*"
  ${While} $1 != ""
    ${If} $1 != "."
    ${AndIf} $1 != ".."
      FindClose $0
      MessageBox MB_ICONEXCLAMATION|MB_OK "$(ChooseEmpty)" /SD IDOK
      Abort
    ${EndIf}
    FindNext $0 $1
  ${EndWhile}
  FindClose $0
FunctionEnd

; Refuse to replace an active copy. Never terminate the editor or a recording.
!macro RequireClosed
  retry:
    ${If} ${FileExists} "$INSTDIR\DogSC.exe"
      System::Call 'kernel32::CreateFileW(w "$INSTDIR\DogSC.exe", i 0x40000000, i 0, p 0, i 3, i 0, p 0) p .r0'
      ${If} $0 == -1
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(CloseApp)" /SD IDCANCEL IDRETRY retry
        Abort
      ${EndIf}
      System::Call 'kernel32::CloseHandle(p r0)'
    ${EndIf}
!macroend

Section "DogSC"
  Call CheckDestination
  !insertmacro RequireClosed
  SetOutPath "$INSTDIR"
  File /r "${WORK}\dist\DogSC\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortCut "$SMPROGRAMS\DogSC.lnk" "$INSTDIR\DogSC.exe"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "DogSC"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\DogSC.exe,0"
  WriteRegStr HKCU "${UNKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "URLInfoAbout" "${PROJECT}"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNKEY}" "EstimatedSize" ${SIZE_KB}
  WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1
SectionEnd

Function DesktopShortcut
  SetOutPath "$INSTDIR"
  CreateShortCut "$DESKTOP\DogSC.lnk" "$INSTDIR\DogSC.exe"
  WriteRegDWORD HKCU "${UNKEY}" "DesktopShortcut" 1
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  !insertmacro RequireClosed
  SetOutPath "$TEMP"
  ReadRegStr $0 HKCU "${UNKEY}" "InstallLocation"
  ${If} $0 == $INSTDIR
    Delete "$SMPROGRAMS\DogSC.lnk"
    ReadRegDWORD $1 HKCU "${UNKEY}" "DesktopShortcut"
    ${If} $1 == 1
      Delete "$DESKTOP\DogSC.lnk"
    ${EndIf}
    DeleteRegKey HKCU "${UNKEY}"
  ${EndIf}
  !include "${WORK}\remove.nsh"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd

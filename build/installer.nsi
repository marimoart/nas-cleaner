Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"

!define APPNAME "NAS Cleaner"
!ifndef VERSION
  !define VERSION "0.0.0"
!endif
Name "${APPNAME} ${VERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\${APPNAME}"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "${APPNAME} ${VERSION}"
Icon "${SRC}\app\icon.ico"
UninstallIcon "${SRC}\app\icon.ico"

!define MUI_ICON "${SRC}\app\icon.ico"
!define MUI_UNICON "${SRC}\app\icon.ico"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_RUN_TEXT "Запустить ${APPNAME}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"

Var IsUpdate

Function LaunchApp
  Exec '"$INSTDIR\runtime\pythonw.exe" "$INSTDIR\app\main.py"'
FunctionEnd

Section "Install"
  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/UPDATE" $R1
  ${IfNot} ${Errors}
    StrCpy $IsUpdate "1"
    Sleep 2500  ; даём старой версии закрыться
  ${EndIf}
  ; старую копию программы заменяем целиком (настройки и индекс лежат отдельно, в %LOCALAPPDATA%\NAS Cleaner)
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\runtime"
  SetOutPath "$INSTDIR"
  File /r "${SRC}\app"
  File /r "${SRC}\runtime"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${APPNAME}.lnk" "$INSTDIR\runtime\pythonw.exe" '"$INSTDIR\app\main.py"' "$INSTDIR\app\icon.ico"
  ${If} $IsUpdate != "1"
    CreateShortcut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\runtime\pythonw.exe" '"$INSTDIR\app\main.py"' "$INSTDIR\app\icon.ico"
  ${EndIf}
  !define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\NASCleaner"
  WriteRegStr HKCU "${UNINST}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST}" "Publisher" "NAS Cleaner"
  WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\app\icon.ico"
  WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
  ${If} $IsUpdate == "1"
    Exec '"$INSTDIR\runtime\pythonw.exe" "$INSTDIR\app\main.py"'
  ${EndIf}
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\${APPNAME}.lnk"
  Delete "$DESKTOP\${APPNAME}.lnk"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\runtime"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NASCleaner"
SectionEnd

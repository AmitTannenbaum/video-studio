; Video Studio - Windows installer (NSIS 3). Build with installer/build.sh.
; Per-user install (no admin prompt): files go to %LOCALAPPDATA%\Programs\VideoStudio,
; then install.bat /quiet sets up Python + libraries + face models inside that folder.
; Command line: /S = silent, /NOSETUP = copy files only (used by the build test).
Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"

!ifndef SRC
  !define SRC "stage"
!endif
!ifndef OUT
  !define OUT "VideoStudio-Setup.exe"
!endif
!ifndef VERSION
  !define VERSION "1.0.0"
!endif
!define NAME_HE "סטודיו וידאו מקומי"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\VideoStudio"

Name "${NAME_HE}"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\VideoStudio"
InstallDirRegKey HKCU "Software\VideoStudio" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
BrandingText "${NAME_HE} ${VERSION}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=0 "ProductName" "Video Studio"
VIAddVersionKey /LANG=0 "FileDescription" "Video Studio installer"
VIAddVersionKey /LANG=0 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "LegalCopyright" "Personal use"

!define MUI_ICON "studio.ico"
!define MUI_UNICON "studio.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "ברוכים הבאים להתקנת ${NAME_HE}"
!define MUI_WELCOMEPAGE_TEXT "התוכנה רצה כולה על המחשב הזה. שום סרטון לא נשלח לאינטרנט.$\r$\n$\r$\nההתקנה תעתיק את הקבצים, ואז תוריד פעם אחת את Python, הספריות ומודלי הפנים (כ-1.5GB). זה לוקח בדרך כלל 5 עד 20 דקות, לפי מהירות האינטרנט.$\r$\n$\r$\nלא צריך הרשאות מנהל.$\r$\n$\r$\nהשתמשו רק בסרטונים ובדמויות שיש לכם זכות להשתמש בהם."
!define MUI_FINISHPAGE_TITLE "ההתקנה הסתיימה"
!define MUI_FINISHPAGE_TEXT "אפשר לפתוח את הסטודיו מקיצור הדרך שעל שולחן העבודה.$\r$\n$\r$\nהסטודיו נפתח בדפדפן, ונסגר כשסוגרים את החלון השחור שלו."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "פתח את הסטודיו עכשיו"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Hebrew"

Var SetupFailed

; Stop studio / ComfyUI processes started from this folder, so files are not locked.
!macro StopRunning
  ; uv's .venv\Scripts\python.exe is a launcher: the real python runs from uv's own folder, so
  ; match the command line too (the studio, and the ComfyUI it starts), not only the path.
  nsExec::Exec `powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | Where-Object { $$_.ExecutablePath -like '$INSTDIR\*' -or $$_.CommandLine -like '*$INSTDIR*' -or $$_.CommandLine -like '*-m studio*' -or $$_.CommandLine -like '*main.py*--disable-auto-launch*--preview-method none*' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"`
  Pop $0
!macroend

Function LaunchApp
  Exec '"$SYSDIR\wscript.exe" "$INSTDIR\start.vbs"'
FunctionEnd

Section "Install"
  StrCpy $SetupFailed "0"
  !insertmacro StopRunning
  SetOutPath "$INSTDIR"
  File /r "${SRC}\*.*"
  File "studio.ico"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "Software\VideoStudio" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "${NAME_HE}"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNKEY}" "Publisher" "Video Studio"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\studio.ico"
  WriteRegStr HKCU "${UNKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1

  CreateShortcut "$DESKTOP\סטודיו וידאו.lnk" "$SYSDIR\wscript.exe" '"$INSTDIR\start.vbs"' "$INSTDIR\studio.ico" 0
  CreateDirectory "$SMPROGRAMS\סטודיו וידאו"
  CreateShortcut "$SMPROGRAMS\סטודיו וידאו\סטודיו וידאו.lnk" "$SYSDIR\wscript.exe" '"$INSTDIR\start.vbs"' "$INSTDIR\studio.ico" 0
  CreateShortcut "$SMPROGRAMS\סטודיו וידאו\הסרת סטודיו וידאו.lnk" "$INSTDIR\Uninstall.exe"
  CreateDirectory "$INSTDIR\data\outputs"
  CreateShortcut "$SMPROGRAMS\סטודיו וידאו\תיקיית התוצאות.lnk" "$INSTDIR\data\outputs"

  ${GetParameters} $R0
  ClearErrors
  ${GetOptions} $R0 "/NOSETUP" $R1
  IfErrors 0 done

  DetailPrint "מתקין את Python, הספריות ומודלי הפנים. זה יכול לקחת כמה דקות..."
  SetDetailsPrint listonly
  nsExec::ExecToLog `"$SYSDIR\cmd.exe" /c ""$INSTDIR\install.bat" /quiet"`
  Pop $0
  SetDetailsPrint both
  StrCmp $0 "0" done
    StrCpy $SetupFailed "1"
    DetailPrint "שלב ההתקנה נכשל (קוד $0)."
    MessageBox MB_ICONEXCLAMATION|MB_OK "הקבצים הותקנו, אבל הורדת הרכיבים לא הושלמה (בדרך כלל בגלל האינטרנט).$\r$\n$\r$\nאפשר פשוט לפתוח את הסטודיו מקיצור הדרך: הוא ימשיך את ההתקנה מאותה נקודה." /SD IDOK
  done:
SectionEnd

Section "Uninstall"
  !insertmacro StopRunning
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "למחוק גם את הסרטונים שיצרתם ואת המודלים שהורדו?$\r$\n$\r$\nלא = הם יישארו בתיקייה:$\r$\n$INSTDIR" /SD IDNO IDYES everything
    RMDir /r "$INSTDIR\studio"
    RMDir /r "$INSTDIR\.venv"
    RMDir /r "$INSTDIR\tests"
    RMDir /r "$INSTDIR\docs"
    Delete "$INSTDIR\README.md"
    Delete "$INSTDIR\install.bat"
    Delete "$INSTDIR\install.sh"
    Delete "$INSTDIR\run.bat"
    Delete "$INSTDIR\start.vbs"
    Delete "$INSTDIR\requirements.txt"
    Delete "$INSTDIR\.gitignore"
    Delete "$INSTDIR\studio.ico"
    Delete "$INSTDIR\Uninstall.exe"
    Goto shortcuts
  everything:
    RMDir /r "$INSTDIR"
  shortcuts:
  Delete "$DESKTOP\סטודיו וידאו.lnk"
  RMDir /r "$SMPROGRAMS\סטודיו וידאו"
  DeleteRegKey HKCU "${UNKEY}"
  DeleteRegKey HKCU "Software\VideoStudio"
SectionEnd

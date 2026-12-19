Unicode true
!include "MUI2.nsh"

!define APP_NAME "EverydAI"
!define APP_VER "1.0.0"
!define APP_PUB "EverydAI Offline"
!define SRC "/home/antigravity/portable-offline-ai-agent"

Name "${APP_NAME} ${APP_VER}"
OutFile "/home/antigravity/EverydAI-Setup.exe"
InstallDir "$LOCALAPPDATA\EverydAI"
InstallDirRegKey HKCU "Software\${APP_NAME}" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!define MUI_ABORTWARNING
!define MUI_ICON "${SRC}/assets/everydai.ico"
!define MUI_UNICON "${SRC}/assets/everydai.ico"
!define MUI_WELCOMEPAGE_TITLE "Selamat Datang di Setup EverydAI"
!define MUI_WELCOMEPAGE_TEXT "Wizard ini akan memasang EverydAI (Asisten AI Offline untuk Daily Life & Office Work).$\r$\n$\r$\nSudah termasuk:$\r$\n- Python 3.12 Embeddable (tanpa perlu install Python manual)$\r$\n- Mesin llama-server.exe (CPU-only)$\r$\n- Mesin whisper-cli.exe & piper.exe (suara offline)$\r$\n$\r$\nModel AI (Qwen 2.5 1.5B, ~1 GB) bisa diunduh 1-klik langsung dari dalam aplikasi saat pertama kali dibuka."

!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION "LaunchEverydAI"
!define MUI_FINISHPAGE_RUN_TEXT "Jalankan EverydAI (Office Work) sekarang"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

Function LaunchEverydAI
  SetOutPath "$INSTDIR"
  ExecShell "" "$INSTDIR\bin\win-x64\python\pythonw.exe" '"$INSTDIR\app.py" --profile office --open-browser'
FunctionEnd

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Section "EverydAI Core & Windows Runtimes" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"

  ; Root files
  File "${SRC}/app.py"
  File "${SRC}/init_portable.py"
  File "${SRC}/run_daily_life.bat"
  File "${SRC}/run_office.bat"
  File "${SRC}/run.sh"
  File "${SRC}/README.md"

  ; Icon asset
  SetOutPath "$INSTDIR\assets"
  File "${SRC}/assets/everydai.ico"

  ; Isolated Windows x64 runtimes (python, llama, whisper, piper)
  SetOutPath "$INSTDIR\bin\win-x64"
  File /r "${SRC}/bin/win-x64/*"
  SetOutPath "$INSTDIR\bin"
  File "${SRC}/bin/README.txt"

  ; Profiles (prompts + starter docs; exclude generated knowledge.db & reminders)
  SetOutPath "$INSTDIR\profiles"
  File /r /x "knowledge.db" /x "reminders.json" /x "__pycache__" /x "*.gguf" "${SRC}/profiles/*"

  ; Support folders
  SetOutPath "$INSTDIR\models"
  File "${SRC}/models/README.txt"
  CreateDirectory "$INSTDIR\models\whisper"
  CreateDirectory "$INSTDIR\models\piper"

  SetOutPath "$INSTDIR\maps"
  File "${SRC}/maps/README.txt"
  File "${SRC}/maps/.gitkeep"

  SetOutPath "$INSTDIR\docs"
  File /r "${SRC}/docs/*"

  SetOutPath "$INSTDIR\output"
  File "${SRC}/output/.gitkeep"

  SetOutPath "$INSTDIR\logs"
  File "${SRC}/logs/.gitkeep"

  ; Registry & Uninstaller
  SetOutPath "$INSTDIR"
  WriteRegStr HKCU "Software\${APP_NAME}" "InstallDir" "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "DisplayName" "${APP_NAME} — Offline AI Assistant"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "DisplayIcon" "$INSTDIR\assets\everydai.ico"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "Publisher" "${APP_PUB}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "DisplayVersion" "${APP_VER}"
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}" "NoRepair" 1

  ; Shortcuts (SetOutPath $INSTDIR sets the working directory for shortcuts)
  SetOutPath "$INSTDIR"
  CreateShortCut "$DESKTOP\EverydAI - Office Work.lnk" "$INSTDIR\bin\win-x64\python\pythonw.exe" '"$INSTDIR\app.py" --profile office --open-browser' "$INSTDIR\assets\everydai.ico" 0
  CreateShortCut "$DESKTOP\EverydAI - Daily Life.lnk" "$INSTDIR\bin\win-x64\python\pythonw.exe" '"$INSTDIR\app.py" --profile daily_life --open-browser' "$INSTDIR\assets\everydai.ico" 0

  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\EverydAI - Office Work.lnk" "$INSTDIR\bin\win-x64\python\pythonw.exe" '"$INSTDIR\app.py" --profile office --open-browser' "$INSTDIR\assets\everydai.ico" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\EverydAI - Daily Life.lnk" "$INSTDIR\bin\win-x64\python\pythonw.exe" '"$INSTDIR\app.py" --profile daily_life --open-browser' "$INSTDIR\assets\everydai.ico" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Folder Export Output.lnk" "$INSTDIR\output" "" "$INSTDIR\assets\everydai.ico" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Uninstall EverydAI.lnk" "$INSTDIR\Uninstall.exe"
SectionEnd

Section "Uninstall"
  Delete "$DESKTOP\EverydAI - Office Work.lnk"
  Delete "$DESKTOP\EverydAI - Daily Life.lnk"
  RMDir /r "$SMPROGRAMS\${APP_NAME}"
  RMDir /r "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}"
  DeleteRegKey HKCU "Software\${APP_NAME}"
SectionEnd

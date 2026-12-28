@echo off
rem Builds DINPUT8.dll. Usage: build.cmd <output folder>
setlocal
for /f "usebackq delims=" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set VS=%%i
call "%VS%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
if not exist "%~1" mkdir "%~1"
cd /d "%~dp0"
rc /nologo /fo "%~1\loader.res" loader.rc || exit /b 1
cl /nologo /O2 /MT /EHsc /W4 /DUNICODE /D_UNICODE /LD loader.cpp /Fo"%~1\loader.obj" /Fe"%~1\DINPUT8.dll" /link /DEF:loader.def "%~1\loader.res" /OPT:REF || exit /b 1
del "%~1\loader.obj" "%~1\loader.res" "%~1\DINPUT8.lib" "%~1\DINPUT8.exp" 2>nul

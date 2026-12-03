@echo off
rem Kompiluje "Farma renderujaca.exe" (dla tworcy aplikacji - nauczyciel tego nie potrzebuje).
cd /d "%~dp0"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /codepage:65001 /target:winexe /optimize+ ^
  /win32manifest:app.manifest /win32icon:farma.ico ^
  /r:System.Windows.Forms.dll /r:System.Drawing.dll ^
  /out:"..\Farma renderujaca.exe" FarmaRenderujaca.cs

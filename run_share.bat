@echo off
REM ---------------------------------------------------------------------------
REM  D2C Profitability - share with the team
REM
REM  Runs the dashboard on this PC and opens a Cloudflare Tunnel so your team
REM  can reach it from anywhere. Your data never leaves this machine - only the
REM  rendered page goes through the tunnel.
REM
REM  KEEP THIS WINDOW OPEN. Closing it takes the dashboard offline.
REM
REM  Style note: the control flow here is deliberately flat - labels and goto
REM  rather than nested if/for blocks. CMD's parser mangles nested parenthesised
REM  blocks in ways that are hard to see and harder to debug on someone else's
REM  machine, and this script has to work first time.
REM ---------------------------------------------------------------------------
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo.
echo ============================================
echo   D2C Profitability - Team Access
echo ============================================
echo.

REM ===========================================================================
REM  1. Find cloudflared, or fetch it
REM ===========================================================================
REM cloudflared is a single self-contained .exe - there is nothing to "install".
REM A copy sitting next to this script works exactly as well as one on the PATH.
REM
REM The winget paths are checked because a fresh `winget install` does not update
REM the PATH of an already-open window: the tool is on disk but `where` cannot
REM see it until a new terminal is opened. That is indistinguishable from "not
REM installed" and is a genuinely confusing dead end.

REM Captured as a full path, not the bare word "cloudflared": cmd.exe only
REM auto-appends .exe and searches PATH for an UNQUOTED command token. Every
REM use of %CFD% below is quoted (correctly, in case of spaces elsewhere on
REM a user's machine), and a quoted bare "cloudflared" with no extension
REM fails to resolve even though the unquoted word would. `where` already
REM did the PATH search; this just keeps its answer instead of discarding it.
set "CFD="
for /f "delims=" %%W in ('where cloudflared 2^>nul') do if not defined CFD set "CFD=%%W"
if not defined CFD if exist "cloudflared.exe" set "CFD=%~dp0cloudflared.exe"
if not defined CFD if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe" set "CFD=%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe"
REM !VAR! rather than %VAR%: "Program Files (x86)" contains a ")" that CMD's
REM parser can swallow. Delayed expansion resolves after parsing, so it is safe.
if not defined CFD if exist "!ProgramFiles(x86)!\cloudflared\cloudflared.exe" set "CFD=!ProgramFiles(x86)!\cloudflared\cloudflared.exe"
if not defined CFD if exist "!ProgramFiles!\cloudflared\cloudflared.exe" set "CFD=!ProgramFiles!\cloudflared\cloudflared.exe"

if defined CFD echo [1/5] cloudflared found.
if defined CFD goto :have_cfd

echo [1/5] cloudflared not found - downloading it now ^(about 70 MB, one time^).
echo       Source: github.com/cloudflare/cloudflared ^(official release^)
echo.
REM Tls12 is forced because Windows PowerShell 5.1 can still default to TLS 1.0,
REM which GitHub refuses outright - the download would fail with a misleading
REM "could not create SSL/TLS secure channel".
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "try { Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe' -OutFile 'cloudflared.exe'; exit 0 } catch { Write-Host $_.Exception.Message; exit 1 }"
if errorlevel 1 goto :dl_failed
if not exist "cloudflared.exe" goto :dl_failed

REM A blocked or intercepted download often still writes a small HTML error
REM page under the right filename, which would then fail confusingly later.
set "_sz=0"
for %%A in ("cloudflared.exe") do set "_sz=%%~zA"
if !_sz! LSS 1000000 goto :dl_small

set "CFD=%~dp0cloudflared.exe"
echo       downloaded.
goto :have_cfd

:dl_small
echo.
echo [ERROR] The downloaded file is only !_sz! bytes, so it is not cloudflared.
echo         Something between this PC and GitHub replaced it - usually a
echo         corporate proxy or a captive wifi portal.
del /q "cloudflared.exe" >nul 2>nul
goto :dl_manual

:dl_failed
echo.
echo [ERROR] Could not download cloudflared. Check the internet connection, or
echo         a proxy / firewall may be blocking github.com.
goto :dl_manual

:dl_manual
echo.
echo         Do it by hand instead, either:
echo             winget install --id Cloudflare.cloudflared
echo         or download the Windows amd64 .exe from
echo             https://github.com/cloudflare/cloudflared/releases/latest
echo         and save it beside this script as  cloudflared.exe
echo.
pause
exit /b 1

:have_cfd

REM ===========================================================================
REM  2. Refuse to expose an unprotected dashboard
REM ===========================================================================
REM This page shows revenue, margins and ad spend. A tunnel URL is reachable by
REM anyone who has it, and random tunnel hostnames do get scanned. So: either a
REM password is set, or a named tunnel is configured (which is what Cloudflare
REM Access sits on top of).

set "PROTECTED="
if exist ".env" findstr /b /c:"DASHBOARD_PASSWORD=" .env >nul 2>nul && set "PROTECTED=password"
if exist "tunnel.yml" set "PROTECTED=named tunnel"
if defined PROTECTED goto :protected

echo.
echo [STOP] This dashboard has no access control, so the tunnel is not being
echo        opened. Anyone with the URL would see your full P^&L, ad spend and
echo        campaign margins.
echo.
echo        Pick one:
echo.
echo        a^) Quick fix - add a line to your .env file:
echo               DASHBOARD_PASSWORD=pick-something-long
echo.
echo        b^) Proper fix - a named tunnel plus Cloudflare Access, so the team
echo           sign in with their own email. See SHARING.md in this folder.
echo.
pause
exit /b 1

:protected
echo [2/5] Access control: !PROTECTED!.

REM ===========================================================================
REM  3. Dependencies
REM ===========================================================================
if exist ".venv\Scripts\python.exe" goto :have_venv
echo [ERROR] No virtual environment here. Run run_windows.bat once first.
pause
exit /b 1

:have_venv
echo [3/5] Checking dependencies...
call ".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet

REM ===========================================================================
REM  4. Start Streamlit, bound to localhost ONLY
REM ===========================================================================
REM 127.0.0.1 matters: the tunnel is then the only way in. Binding to 0.0.0.0
REM would also expose the dashboard to everyone on the office network and to
REM anything else that can route to this machine - a path that skips Cloudflare
REM Access entirely, which is a quiet way to lose the protection you just set up.

echo [4/5] Starting the dashboard on http://localhost:8501 ...
REM No inner "cmd /c" wrapper: cmd.exe does not treat \" as an escaped quote
REM the way C/shell do, so nesting one quoted cmd /c string inside another
REM silently mangles the python.exe path into an unrecognized command. `start`
REM can launch the exe directly with its own quoted args, which sidesteps the
REM nested-quoting problem entirely.
start "D2C dashboard" /min "%~dp0.venv\Scripts\python.exe" -m streamlit run "%~dp0app.py" --server.port 8501 --server.address 127.0.0.1 --server.headless true --browser.gatherUsageStats false

echo       waiting for it to come up...
set /a _tries=0

:waitloop
set /a _tries+=1
timeout /t 2 /nobreak >nul
powershell -NoProfile -Command "try{if((Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8501/_stcore/health -TimeoutSec 2).StatusCode -eq 200){exit 0}else{exit 1}}catch{exit 1}"
if not errorlevel 1 goto :app_up
if !_tries! LSS 30 goto :waitloop

echo.
echo [ERROR] The dashboard did not start within 60 seconds. Run run_windows.bat
echo         on its own - it will show the actual error.
pause
exit /b 1

:app_up
echo       up.

REM ===========================================================================
REM  5. Open the tunnel
REM ===========================================================================
echo [5/5] Opening the Cloudflare Tunnel...
echo.
if exist "tunnel.yml" goto :named_tunnel

echo       Quick tunnel. Cloudflare will print a
echo       https://....trycloudflare.com  address in a box below - that is the
echo       one to send your team, along with the password.
echo.
echo       This URL CHANGES every time you run this file. For a permanent
echo       address and per-person logins, see SHARING.md.
echo.
"!CFD!" tunnel --url http://127.0.0.1:8501
goto :closed

:named_tunnel
echo       Using your named tunnel - the team URL is the hostname in tunnel.yml.
echo.
"!CFD!" tunnel --config tunnel.yml run

:closed
echo.
echo Tunnel closed - the dashboard is no longer reachable by your team.
pause
endlocal

@echo off
rem R-CCS Bridge: one command to refresh and restart. Usage: rccs [refresh|restart|update <zip>|harvest|enrich|match|schedule|status|logs|backup|stop|path]
setlocal EnableExtensions
set "HOMEDIR=%~dp0"
if defined RCCS_HOME set "HOMEDIR=%RCCS_HOME%"
cd /d "%HOMEDIR%"
set "CMD=%~1"
set "DOUBLECLICK="
echo %cmdcmdline% | find /i "/c" >nul && set "DOUBLECLICK=1"
if "%CMD%"=="" set "CMD=refresh"
set "PORT=8080"
if exist .env for /f "tokens=2 delims==" %%a in ('findstr /b /c:"BRIDGE_PORT=" .env 2^>nul') do set "PORT=%%a"
set "URL=http://127.0.0.1:%PORT%"

if /i "%CMD%"=="path" goto :addpath
docker info >nul 2>&1
if errorlevel 1 (
  echo [rccs] Docker is not running. Start Docker Desktop, wait until it is ready, then run rccs again.
  goto :end
)
if not exist .env if exist .env.example copy /y .env.example .env >nul

if /i "%CMD%"=="refresh" goto :refresh
if /i "%CMD%"=="restart" goto :restart
if /i "%CMD%"=="update"  goto :update
if /i "%CMD%"=="harvest" goto :harvest
if /i "%CMD%"=="enrich" goto :enrich
if /i "%CMD%"=="match"   goto :match
if /i "%CMD%"=="schedule" goto :schedule
if /i "%CMD%"=="status"  goto :status
if /i "%CMD%"=="logs"    goto :logs
if /i "%CMD%"=="backup"  goto :backup
if /i "%CMD%"=="stop"    goto :stop
echo Unknown command "%CMD%". Use: refresh ^| restart ^| update ^<zip^> ^| harvest ^| enrich ^| match ^| schedule ^| status ^| logs ^| backup ^| stop ^| path
goto :end

:refresh
echo [rccs] Rebuilding and restarting (data and .env are kept)...
docker compose up -d --build
if errorlevel 1 ( echo [rccs] docker compose failed. & goto :end )
goto :wait

:restart
echo [rccs] Restarting...
docker compose up -d --force-recreate
if errorlevel 1 ( echo [rccs] docker compose failed. & goto :end )
goto :wait

:wait
echo [rccs] Waiting for %URL% ...
for /l %%i in (1,1,90) do (
  curl.exe -s -f "%URL%/api/health" >nul 2>&1 && goto :up
  timeout /t 2 /nobreak >nul
)
echo [rccs] The service did not become healthy. Run: rccs logs
goto :end
:up
for /f "delims=" %%a in ('curl.exe -s "%URL%/api/health"') do echo [rccs] %%a
echo [rccs] Ready: %URL%
if not defined RCCS_NOOPEN start "" "%URL%/"
goto :end

:update
if "%~2"=="" ( echo Usage: rccs update path\to\rccs-bridge-vX.zip & goto :end )
if not exist "%~2" ( echo [rccs] File not found: %~2 & goto :end )
rem Run the update from a temporary copy of this script: the update overwrites rccs.bat, and a batch file that is
rem replaced while it is running loses its place.
if defined RCCS_SELF goto :upd2
copy /y "%~f0" "%TEMP%\rccs-self.bat" >nul
set "RCCS_SELF=1"
set "RCCS_HOME=%HOMEDIR%"
call "%TEMP%\rccs-self.bat" update "%~f2"
goto :end
:upd2
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "STAMP=%%t"
set "TMPD=%TEMP%\rccs-update-%RANDOM%"
mkdir "%TMPD%" & tar -xf "%~2" -C "%TMPD%"
if errorlevel 1 ( echo [rccs] Could not unpack the zip. & goto :end )
set "SRC=%TMPD%\rccs-bridge"
if not exist "%SRC%" set "SRC=%TMPD%"
if exist data ( mkdir "data\_backup\%STAMP%" >nul 2>&1 & copy /y data\*.yaml "data\_backup\%STAMP%\" >nul )
robocopy "%SRC%" "%HOMEDIR%." /E /XF .env *.db *.zip /XD _backup __pycache__ .git /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 ( echo [rccs] Copy failed. & goto :end )
echo [rccs] Files updated (your data\*.yaml was backed up to data\_backup\%STAMP%).
set "RCCS_NOPAUSE=1"
rem hand over to a fresh copy of this script: the running one may just have been replaced on disk
( cmd /c ""%HOMEDIR%rccs.bat" refresh" & exit /b )

:harvest
echo [rccs] Refreshing all teams (can take several minutes)...
curl.exe -s -m 1500 -X POST -H "Content-Type: application/json" -d "{\"force\":true}" "%URL%/api/teams/refresh"
echo.
echo [rccs] Running one company-discovery cycle...
curl.exe -s -m 1500 -X POST -H "Content-Type: application/json" -d "{}" "%URL%/api/discovery/run"
echo.
echo [rccs] Starting company enrichment in the background...
curl.exe -s -m 60 -X POST -H "Content-Type: application/json" -d "{}" "%URL%/api/enrich/run"
echo.
goto :end

:enrich
echo [rccs] Starting company enrichment (links, profile, news) in the background; follow it in Companies - Data tools.
curl.exe -s -m 60 -X POST -H "Content-Type: application/json" -d "{}" "%URL%/api/enrich/run"
echo.
goto :end

:match
echo [rccs] Starting team x company matchmaking (light pass, then AI deep-dive of promising pairs) in the background; follow it in the Matchmaking tab.
curl.exe -s -m 60 -X POST -H "Content-Type: application/json" -d "{}" "%URL%/api/matchmaking/run"
echo.
goto :end

:schedule
docker compose exec -T api python -m bridge.cli schedule
goto :end

:status
curl.exe -s "%URL%/api/health"
echo.
docker compose ps
goto :end

:logs
docker compose logs --tail 80
goto :end

:backup
if not exist backup mkdir backup
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"') do set "BK=bridge-%%t.db"
docker compose exec -T api python -c "import sqlite3;s=sqlite3.connect('/var/lib/bridge/bridge.db');d=sqlite3.connect('/tmp/backup.db');s.backup(d);d.close()"
docker compose cp api:/tmp/backup.db "backup\%BK%"
echo [rccs] Saved backup\%BK%
goto :end

:stop
docker compose down
goto :end

:addpath
set "RDIR=%~dp0"
if "%RDIR:~-1%"=="\" set "RDIR=%RDIR:~0,-1%"
powershell -NoProfile -Command "$d=$env:RDIR; $p=[Environment]::GetEnvironmentVariable('Path','User'); if(-not $p){$p=''}; if(($p -split ';') -contains $d){'[rccs] already on PATH: '+$d}else{[Environment]::SetEnvironmentVariable('Path',($p.TrimEnd(';')+';'+$d).TrimStart(';'),'User'); '[rccs] added to your user PATH: '+$d}"
echo [rccs] Open a NEW terminal window, then type: rccs   (works from any folder)
goto :end

:end
if defined DOUBLECLICK if not defined RCCS_NOPAUSE pause
endlocal

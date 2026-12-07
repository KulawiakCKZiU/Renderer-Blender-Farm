# Instalator agenta farmy renderujacej Blender.
# Nie uruchamiaj tego pliku bezposrednio - serwer nauczyciela podstawia adres i token.
# Na stanowisku (sam poprosi o uprawnienia administratora):
#   powershell -NoProfile -ExecutionPolicy Bypass -Command "irm 'http://ADRES-NAUCZYCIELA:8765/install.ps1?token=TOKEN' | iex"

function Install-BlenderFarmAgent {
    $ErrorActionPreference = 'Stop'
    $MasterUrl = '__MASTER_URL__'
    $Token = '__TOKEN__'
    $Dest = Join-Path $env:ProgramData 'BlenderFarm'
    $TaskName = 'BlenderFarmAgent'
    $Files = @(__AGENT_FILES__)

    $principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        # Bez uprawnien administratora: uruchom instalacje ponownie w nowym oknie, z prosba o zgode (UAC).
        Write-Host 'Potrzebne sa uprawnienia administratora - Windows zapyta o zgode. Kliknij "Tak".' -ForegroundColor Yellow
        $cmd = "irm '$MasterUrl/install.ps1?token=$Token' | iex"
        try {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-Command', $cmd) | Out-Null
            Write-Host 'Instalacja trwa w nowym oknie. To okno mozna zamknac.' -ForegroundColor Green
        } catch {
            Write-Host 'Nie udzielono zgody administratora - instalacja przerwana. Uruchom polecenie ponownie i kliknij "Tak".' -ForegroundColor Red
        }
        return
    }

    Write-Host '== Instalacja agenta farmy renderujacej ==' -ForegroundColor Cyan

    # --- Python (wymagany do dzialania agenta)
    function Find-Pythonw {
        $candidates = @()
        $candidates += Get-ChildItem 'C:\Program Files\Python3*\pythonw.exe' -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object FullName
        $candidates += Get-ChildItem 'C:\Python3*\pythonw.exe' -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object FullName
        $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike '*WindowsApps*') { $candidates += $cmd.Source }
        return $candidates | Select-Object -First 1
    }
    $pythonw = Find-Pythonw
    if (-not $pythonw) {
        Write-Host 'Nie znaleziono Pythona - instaluje go przez winget (dla wszystkich uzytkownikow)...'
        if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
            Write-Host 'Brak programu winget. Zainstaluj Pythona recznie z python.org (opcja "Install for all users") i uruchom instalator ponownie.' -ForegroundColor Red
            return
        }
        winget install --id Python.Python.3.12 -e --scope machine --silent --accept-package-agreements --accept-source-agreements
        $pythonw = Find-Pythonw
        if (-not $pythonw) {
            Write-Host 'Instalacja Pythona nie powiodla sie. Zainstaluj go recznie z python.org i sprobuj ponownie.' -ForegroundColor Red
            return
        }
    }
    Write-Host "Python: $pythonw"

    # --- zatrzymanie poprzedniej wersji
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    }
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -like '*BlenderFarm*agent.py*' } |
        ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

    # --- pliki agenta z komputera nauczyciela
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    foreach ($f in $Files) {
        Invoke-WebRequest -UseBasicParsing -Uri "$MasterUrl/api/agent/file?name=$f" -Headers @{ 'X-Farm-Token' = $Token } -OutFile (Join-Path $Dest $f)
    }
    $config = @{ master = $MasterUrl; token = $Token; threads = 0 } | ConvertTo-Json
    [IO.File]::WriteAllText((Join-Path $Dest 'agent.json'), $config, (New-Object Text.UTF8Encoding($false)))
    Write-Host "Pliki agenta zapisane w $Dest"

    # --- autostart: przy starcie systemu + co 5 minut kontrola, czy agent dziala
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$Dest\agent.py`"" -WorkingDirectory $Dest
    $triggers = @(
        (New-ScheduledTaskTrigger -AtStartup),
        (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5))
    )
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $taskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Principal $taskPrincipal `
        -Settings $taskSettings -Description 'Agent farmy renderujacej Blender' -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName

    Write-Host ''
    Write-Host 'Gotowe! Stanowisko pojawi sie w panelu nauczyciela w ciagu kilku sekund.' -ForegroundColor Green
    Write-Host 'Blender zostanie pobrany automatycznie z komputera nauczyciela.'
    Write-Host "Dziennik agenta: $Dest\agent.log"
}

Install-BlenderFarmAgent

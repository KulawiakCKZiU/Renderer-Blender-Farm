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
    $ProgressPreference = 'SilentlyContinue'   # pasek postepu bardzo spowalnia pobieranie
    $pythonw = Find-Pythonw
    if (-not $pythonw) {
        Write-Host 'Nie znaleziono Pythona - instaluje go (dla wszystkich uzytkownikow)...'
        $setup = Join-Path $env:TEMP 'farma-python-setup.exe'
        $sources = @(
            @{ Name = 'komputer nauczyciela'; Url = "$MasterUrl/api/agent/python_installer"; Headers = @{ 'X-Farm-Token' = $Token } },
            @{ Name = 'python.org'; Url = '__PYTHON_URL__'; Headers = @{} }
        )
        $ok = $false
        foreach ($src in $sources) {
            try {
                Write-Host "  Pobieram instalator Pythona: $($src.Name)..."
                Invoke-WebRequest -UseBasicParsing -Uri $src.Url -Headers $src.Headers -OutFile $setup
                # Uruchamiamy tylko instalator podpisany przez Python Software Foundation.
                $sig = Get-AuthenticodeSignature $setup
                if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
                    Write-Host "  Instalator nie ma prawidlowego podpisu ($($sig.Status)) - pomijam." -ForegroundColor Yellow
                    continue
                }
                Write-Host '  Instaluje Pythona (to moze potrwac 1-3 minuty)...'
                $p = Start-Process -FilePath $setup -Wait -PassThru -ArgumentList @(
                    '/quiet', 'InstallAllUsers=1', 'PrependPath=0', 'Include_test=0', 'Include_doc=0',
                    'Include_launcher=0', 'Shortcuts=0', 'AssociateFiles=0')
                Write-Host "  Instalator Pythona zakonczyl prace (kod $($p.ExitCode))."
                $ok = $true
                break
            } catch {
                Write-Host "  Nie udalo sie: $($_.Exception.Message)" -ForegroundColor Yellow
            }
        }
        Remove-Item $setup -ErrorAction SilentlyContinue
        $pythonw = Find-Pythonw
        if (-not $pythonw -and (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
            Write-Host '  Ostatnia proba: winget...'
            try {
                winget install --id Python.Python.3.13 -e --source winget --scope machine --silent --accept-package-agreements --accept-source-agreements
            } catch { }
            $pythonw = Find-Pythonw
        }
        if (-not $pythonw) {
            Write-Host 'Instalacja Pythona nie powiodla sie. Zainstaluj go recznie z python.org (opcja "Install for all users") i uruchom instalator ponownie.' -ForegroundColor Red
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

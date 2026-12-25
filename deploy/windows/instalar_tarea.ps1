# Registra dos tareas programadas de Windows: la que ejecuta `python main.py pendientes`
# cada 15 minutos y la que deja en marcha el menu de Telegram (`escuchar`). Uso (PowerShell, no hace falta ser administrador):
#   .\deploy\windows\instalar_tarea.ps1
#   .\deploy\windows\instalar_tarea.ps1 -Proyecto "D:\mister_bot"
param(
    # Por defecto, dos carpetas por encima de este script (la raíz del proyecto).
    [string]$Proyecto = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path,
    [string]$Nombre = "MisterBot"
)

# pythonw.exe: sin ventana de consola que aparezca cada 15 minutos.
$python = Join-Path $Proyecto ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $python)) {
    Write-Error "No existe $python. Crea el entorno virtual primero (python -m venv .venv)."
    exit 1
}

$accion = New-ScheduledTaskAction -Execute $python -Argument "main.py pendientes" `
    -WorkingDirectory $Proyecto

# Cada 15 minutos, indefinidamente.
$disparador = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 15)

# -StartWhenAvailable: si el equipo estaba apagado o dormido, la tarea se ejecuta
# en cuanto vuelva (el bot recupera lo que se haya perdido).
$ajustes = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName $Nombre -Action $accion -Trigger $disparador `
    -Settings $ajustes -Description "Mister Bot: ejecuta las tareas pendientes" -Force | Out-Null
Write-Host "Tarea '$Nombre' registrada: ejecuta 'pendientes' cada 15 minutos."

# El menu de Telegram: un proceso que no termina. Se lanza cada 15 minutos y, si ya esta
# en marcha, no pasa nada (IgnoreNew): asi arranca con el equipo y vuelve si se cae, sin
# necesitar permisos de administrador (el disparador "al iniciar sesion" puede pedirlos).
$accionMenu = New-ScheduledTaskAction -Execute $python -Argument "main.py escuchar" `
    -WorkingDirectory $Proyecto
$ajustesMenu = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "$Nombre-menu" -Action $accionMenu -Trigger $disparador `
    -Settings $ajustesMenu -Description "Mister Bot: menu de Telegram" -Force | Out-Null
Start-ScheduledTask -TaskName "$Nombre-menu"
Write-Host "Tarea '$Nombre-menu' en marcha: escribe /start a tu bot en Telegram."

# --- Alternativa: un proceso permanente (`servicio`) que arranca al iniciar sesión ---
# Úsala en lugar de lo anterior (no instales las dos cosas a la vez).
#
# $accion = New-ScheduledTaskAction -Execute $python -Argument "main.py servicio" `
#     -WorkingDirectory $Proyecto
# $disparador = New-ScheduledTaskTrigger -AtLogOn
# $ajustes = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries `
#     -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
#     -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
# Register-ScheduledTask -TaskName "$Nombre-servicio" -Action $accion `
#     -Trigger $disparador -Settings $ajustes -Force

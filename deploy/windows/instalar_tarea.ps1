# Registra una tarea programada de Windows que ejecuta `python main.py pendientes`
# cada 15 minutos. Uso (PowerShell, no hace falta ser administrador):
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

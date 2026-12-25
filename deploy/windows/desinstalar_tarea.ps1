# Elimina las tareas programadas creadas con instalar_tarea.ps1.
param(
    [string]$Nombre = "MisterBot"
)

foreach ($n in @($Nombre, "$Nombre-menu", "$Nombre-servicio")) {
    if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $n
        Unregister-ScheduledTask -TaskName $n -Confirm:$false
        Write-Host "Tarea '$n' eliminada."
    }
}

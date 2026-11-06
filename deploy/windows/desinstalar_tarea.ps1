# Elimina la tarea programada creada con instalar_tarea.ps1.
param(
    [string]$Nombre = "MisterBot"
)

foreach ($n in @($Nombre, "$Nombre-servicio")) {
    if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $n -Confirm:$false
        Write-Host "Tarea '$n' eliminada."
    }
}

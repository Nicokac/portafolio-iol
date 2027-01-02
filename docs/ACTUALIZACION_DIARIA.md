# Actualización diaria en Windows

El comando `actualizar_todo` trae la cartera de IOL, los precios de tus activos, el dólar, la inflación, las tasas y los precios del mercado. Cada día hábil que corre suma un día al historial, que hace falta para medir la volatilidad.

No necesita Redis ni Celery, ni que el sitio esté abierto.

## Programarlo

Abrí **PowerShell**, entrá a la carpeta del proyecto y pegá:

```powershell
$proyecto = (Get-Location).Path
$accion = New-ScheduledTaskAction -Execute "$proyecto\venv\Scripts\python.exe" -Argument "manage.py actualizar_todo" -WorkingDirectory $proyecto
$horario = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 18:30
$opciones = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName "Portafolio IOL" -Action $accion -Trigger $horario -Settings $opciones
```

Corre de lunes a viernes a las 18:30, con el mercado cerrado. Si la PC estaba apagada, corre cuando la prendés e iniciás sesión. Mientras corre puede verse una ventana negra.

## Probarlo

```powershell
Start-ScheduledTask -TaskName "Portafolio IOL"
```

A los dos minutos, **Estado de los datos** tiene que mostrar la fecha en «Última actualización automática».

## Sacarlo

```powershell
Unregister-ScheduledTask -TaskName "Portafolio IOL"
```

## Si falla

Corré `python manage.py actualizar_todo` con el entorno virtual activado: muestra qué fuente falló. Con la clave de IOL mal escrita en `.env` no insiste, para no bloquear la cuenta.

## Ganancia por mes: precios viejos

Evolución reparte tu ganancia entre los meses con los precios de cada fecha. Para completar los de años anteriores, corré una sola vez, después de importar todos tus movimientos:

```
python manage.py sync_iol_historical_prices --desde-inicio
```

Busca en Yahoo y, si no alcanza, en IOL. Si se corta, volvé a correrlo: no repite lo que ya está completo. Lo que diga "sin precios" o "no cotiza" se estima.

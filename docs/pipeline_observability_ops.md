# Estado de los datos (`/ops/`)

Dice hasta qué día llega cada dato, dónde se usa y cómo actualizarlo. Abrir la página no consulta servicios externos: lee solo la base.

La decisión está en `DECISIONS.md` (D-024). Cómo programar la tarea diaria, en `ACTUALIZACION_DIARIA.md`.

## De dónde sale

- `get_estado_datos()` en `apps/dashboard/selectors.py` arma las filas
- `apps/dashboard/estado_datos.py` decide el estado de cada una
- `actualizar_todo()` en `apps/core/services/actualizacion_service.py` trae los datos, desde el botón o desde el comando diario

## Qué muestra

| Dato | Atrasado después de | Cómo se actualiza |
|---|---|---|
| Cartera y cuentas | 4 días | IOL |
| Dólar oficial, MEP y CCL, UVA, BADLAR, riesgo país | 7 días | Macro |
| IPC | 80 días, porque es mensual | Macro |
| Precios del mercado | 7 días | Mercado |
| Precios de tus activos | 7 días | Precios |
| Aportes y retiros | 31 días | Importar movimientos |

Arriba avisa si el total de alguna foto diaria no coincide con sus partes. Debajo de la tabla están los días guardados en el último año y la última actualización automática.

## Estados

- **Al día**: el dato está dentro del plazo de la tabla
- **Sin novedades de la fuente**: está viejo, pero se consultó hace dos días o menos: la fuente no publicó nada nuevo
- **Atrasado**: está viejo y hace más de dos días que no se consulta
- **Sin datos**: no hay ningún dato

## Si algo está atrasado

1. Usar **Actualizar todo** o el botón de la fila. Una fuente que falla no frena a las demás.
2. Si falla siempre, correr `python manage.py actualizar_todo`: muestra qué fuente falló.
3. Si falta la fecha de la última actualización automática, revisar la tarea de Windows.

## Qué no cubre

- No manda avisos: hay que abrir la página.
- `PipelineObservabilityService`, el resumen técnico que esta página mostraba antes, sigue en el código pero ninguna página lo usa.

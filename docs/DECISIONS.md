# DECISIONS.md — Portafolio IOL

Registro de decisiones de diseño que una auditoría podría marcar como issue.

---

## D-001 — Celery beat_schedule eliminado de celery.py

**Issue relacionada:** H-OPS-03  
**Fecha:** 2026-03-09  
**Estado:** ✅ Implementado

### Contexto
`celery.py` definía `beat_schedule` hardcodeado mientras `settings/base.py` configuraba
`CELERY_BEAT_SCHEDULER = DatabaseScheduler`. El `DatabaseScheduler` ignora `app.conf.beat_schedule`
por diseño, por lo que las tasks nunca se ejecutaban automáticamente.

### Decisión
Eliminar `beat_schedule` de `celery.py`. Las tasks periódicas se configuran exclusivamente
desde el admin de Django (`/admin/django_celery_beat/`) cuando Celery esté operativo.

### Riesgo aceptado
Las tasks no se ejecutan automáticamente hasta que se configuren desde el admin.
Aceptable mientras el entorno de producción no tenga Redis disponible (Render Free Tier).

---

## D-002 — Celery/Redis postergado para fase posterior

**Issue relacionada:** H-OPS-05  
**Fecha:** 2026-03-09  
**Estado:** ⏳ Pendiente

### Contexto
Celery requiere Redis como broker. Render Free Tier no incluye Redis.
La app tiene tareas de sincronización con IOL API definidas pero no operativas.

### Decisión
Mantener Celery en el proyecto sin operarlo en producción hasta definir
la estrategia de infraestructura (Render Hobby Tier con Redis, o reemplazo por APScheduler).

### Riesgo aceptado
Las sincronizaciones automáticas con IOL API no corren en producción.
Los datos del portafolio requieren actualización manual hasta resolver este punto.

---

## D-003 - PortfolioParameters blindado con validacion y constraints

**Issue relacionada:** H04  
**Fecha:** 2026-03-22  
**Estado:** Implementado

### Contexto
`PortfolioParameters` dependia de validaciones en Python para comprobar que la asignacion objetivo sumara `100` y que ciertos porcentajes quedaran dentro de rangos razonables.

Eso dejaba una brecha entre:

- validacion de aplicacion
- persistencia real en base de datos

### Decision
Blindar `PortfolioParameters` en dos niveles:

- validacion de modelo con `clean()` para errores legibles
- `CheckConstraint` en base para rangos y suma total de targets

Ademas, el endpoint de actualizacion de parametros ahora ejecuta `full_clean()` antes de guardar para devolver `400` controlado en lugar de fallas opacas.

### Riesgo aceptado
La restriccion de `risk_free_rate` queda acotada a `-100..100` como rango operativo conservador.
Si mas adelante aparece un caso real que requiera otro rango, el ajuste debe hacerse de forma explicita con migracion y tests.


---

## D-004 - IOLToken guardado de forma atomica

**Issue relacionada:** H09  
**Fecha:** 2026-03-22  
**Estado:** Implementado

### Contexto
`IOLToken.save_token()` eliminaba todos los tokens y luego creaba uno nuevo.

Ese patron introducia una ventana de inconsistencia: si el `create()` fallaba despues del `delete()`, la app podia quedar sin token persistido valido.

### Decision
Mantener la semantica operativa de un unico token vigente, pero reemplazar `delete() + create()` por actualizacion atomica dentro de transaccion.

Comportamiento final:

- si no existe token, se crea uno nuevo
- si existe uno, se reutiliza la fila mas reciente
- cualquier fila extra se purga dentro de la misma transaccion

### Riesgo aceptado
Se mantiene la decision de negocio de guardar un unico token IOL vigente en base.
Si en el futuro aparece un caso multi-cuenta o multi-credencial, el modelo debe evolucionar explicitamente en lugar de acumular multiples filas implicitas.


---

## D-005 - Data stamp cacheado para selectors del dashboard

**Issue relacionada:** B1  
**Fecha:** 2026-03-22  
**Estado:** Implementado

### Contexto
Los selectors del dashboard ya tenian cache por resultado, pero cada llamada cacheada recalculaba de todos modos el `data_stamp` consultando tablas base para invalidacion.

En pantallas densas como `Resumen` y `Planeacion`, eso multiplicaba queries de bajo valor aun cuando el resultado principal ya estaba cacheado.

### Decision
Cachear tambien el `data_stamp` durante la misma ventana TTL de los selectors.

Con esto:

- la primera llamada sigue calculando el stamp desde base

---

## D-006 - Planeacion incorpora costo operativo observado como senal tactica

**Issue relacionada:** P-OPS-01  
**Fecha:** 2026-03-24  
**Estado:** Implementado

### Contexto
`Planeacion` ya usaba huella operativa reciente para cobertura y fragmentacion, pero seguia faltando una lectura compacta del costo observado en ejecuciones comparables.

### Decision
Agregar una senal tactica de costo visible usando `aranceles visibles / monto ejecutado comparable` sobre operaciones terminadas recientes de `OperacionIOL`.

La decision engine ahora diferencia entre:

- falta de cobertura operativa
- fragmentacion operativa
- costo observado alto o a vigilar

### Riesgo aceptado
La metrica usa aranceles visibles y monto ejecutado como proxy operativo simple.
No modela todavia spread, slippage ni conversion FX implicita, por lo que se interpreta como friccion observada minima y no como costo total de ejecucion.
- las siguientes llamadas dentro de la ventana reutilizan ese stamp sin nuevas queries
- se reduce el costo repetido de invalidacion en cargas consecutivas del dashboard

### Riesgo aceptado
Se acepta una ventana corta de consistencia igual al TTL ya existente de los selectors.
No se introdujo una estrategia mas compleja de invalidacion inmediata para mantener el cambio acotado y de bajo riesgo.


---

## D-006 - Indices operativos para alertas e historial incremental

**Issue relacionada:** B2  
**Fecha:** 2026-03-22  
**Estado:** Implementado

### Contexto
El producto consulta con frecuencia:

- alertas activas por severidad y fecha
- snapshots incrementales por usuario, estado manual, backlog front y baseline

Los modelos ya estaban funcionales, pero no reflejaban esas rutas de acceso en indices especificos.

### Decision
Agregar indices operativos acotados a los filtros y ordenes que hoy usa el producto:

- `Alert(is_active, severidad, created_at)`
- `IncrementalProposalSnapshot(user, manual_decision_status, created_at)`
- `IncrementalProposalSnapshot(user, is_backlog_front, manual_decision_status, created_at)`
- `IncrementalProposalSnapshot(user, is_tracking_baseline, created_at)`

### Riesgo aceptado
Se agrega costo marginal de escritura por mantenimiento de indices, aceptado porque el producto prioriza lectura operativa rapida y los volumnes de escritura siguen siendo moderados.
# Decisions

## 2026-03-22 - Planeacion reutiliza metricas reales de operaciones para futuras compras

Se agrego una lectura compacta de `Huella real de ejecucion reciente` en `Planeacion`.

Decision:

- reutilizar `OperacionIOL` ya persistido
- reutilizar `build_operation_execution_analytics_context()` de `apps/operaciones_iol/selectors.py`
- no abrir una tabla nueva ni un servicio paralelo de slippage

Motivo:

- el repo ya tenia datos reales de fills, aranceles y monto ejecutado
- faltaba exponerlos en la decision de compra futura dentro de `Planeacion`
- el ROI inmediato es mayor que inventar una capa cuantitativa nueva

Limite deliberado:

- la lectura sigue siendo tactica y reciente
- no se modela slippage robusto
- no se persiste una serie propia de calidad de ejecucion por simbolo

## 2026-03-22 - El motor de decision usa huella operativa real como compuerta aparte

Se agrego `operation_execution_signal` al `decision_engine_summary`.

Decision:

- separar la huella operativa real de la senal de liquidez reciente
- bloquear o degradar la recomendacion cuando falte evidencia operativa comparable
- no mezclar esta capa con `parking`

Motivo:

- `parking`, liquidez reciente de mercado y ejecucion real no son el mismo problema
- una propuesta puede tener mercado razonable pero no tener referencia operativa propia suficiente
- la decision mensual necesitaba distinguir esa falta de evidencia antes de ejecutar

Efecto actual:

- `execution_gate` puede pasar a `review_execution`
- la confianza baja si la huella operativa es parcial, ausente o muy fragmentada
- el tracking payload ya persiste esta senal de governance

## 2026-03-22 - La propuesta sugerida expone calidad operativa por simbolo

Se agrego una lectura comparativa por simbolo dentro de la propuesta preferida.

Decision:

- no cambiar el ranking base de propuestas
- agregar una capa de lectura operativa por tramo de compra
- marcar cual simbolo tiene mejor huella operativa visible y cual pide mas validacion

Motivo:

- una propuesta multi-activo puede ser buena en agregado pero muy desigual en ejecutabilidad
- el usuario necesitaba ver rapido que tramo parece mas limpio y cual conviene tratar con mas cautela

Efecto actual:

- la propuesta sugerida puede indicar `Ejecutar primero`
- no cambia el ranking global de propuestas
- solo ordena mejor la lectura operativa dentro de la propuesta ya elegida

- La reaplicacion de propuestas al comparador manual tambien preserva el orden de ejecucion sugerido por simbolo cuando esa metadata ya existe en la propuesta preferida.

- El comparador manual ahora resume la readiness operativa del mejor plan usando la misma senal de ejecucion real que la propuesta sugerida principal.

- Cuando dos planes manuales quedan dentro de una brecha corta de score, el comparador puede desempatar por calidad operativa real y deja esa razon visible en UI.

- El comparador por candidato tambien puede desempatar por calidad operativa real cuando dos activos del mismo bloque quedan muy cerca en score.

- El comparador por split tambien reutiliza la huella real de ejecucion para resumir readiness y desempatar entre concentrar o dividir cuando el score queda muy cerca.

- Los comparadores por candidato, split y manual ahora muestran la readiness operativa por fila para no depender solo del resumen superior.

- El comparador incremental general tambien expone readiness operativa por fila para las variantes automaticas del aporte mensual.

- Los cuatro comparadores incrementales ahora comparten un mismo payload de summary y partials de template para reducir duplicacion de labels, badges y bloques de readiness.
- La unificacion mantiene fallback sobre los contratos previos del contexto para no romper tests de vista ni ramas con payload minimo.
- Los comparadores incremental general, por candidato, por split y manual ahora aceptan filtro por readiness operativa (`all`, `ready`, `review_execution`, `monitor`) sobre el set visible, sin alterar el score base ni la heuristica de ranking.
- Los formularios de comparadores incrementales ahora preservan el estado util de los otros comparadores mediante hidden inputs y reset URLs especificos para evitar perder contexto de trabajo dentro de `Planeacion`.
- `Planeacion` ahora resume arriba del bloque de exploracion que comparadores siguen activos, que bloque se esta evaluando y que filtros de readiness siguen aplicados para reducir friccion de navegacion.
- Ese resumen superior ahora tambien ofrece CTAs rapidos para saltar al comparador activo y limpiar solo ese contexto puntual sin perder el resto del trabajo visible.

---

## D-007 — Descomposicion modular de `apps/dashboard/selectors.py`

**Fecha:** 2026-03-25
**Estado:** ✅ Implementado

### Por que se refactorizo

`selectors.py` habia crecido hasta ~1600 lineas acumulando funciones de dominio muy distintos: portfolio, distribucion, riesgo, analitica mensual, incrementales de simulacion, backlog, seguimiento y orchestradores de decision. La falta de cohesion interna dificultaba el testing unitario, obligaba a mocks de namespaces globales y acoplaba indirectamente todos los modulos entre si.

### Zonas extraidas

Extraer `selectors.py` en modulos funcionales acotados, en cinco zonas:

| Zona | Modulo destino | Contenido |
| ---- | -------------- | --------- |
| 1 | `selector_cache.py`, `portfolio_analytics.py`, `portfolio_distribution.py`, `portfolio_risk.py` | cache, analytics mensual, distribuciones y riesgo |
| 2 | `portfolio_enrichment.py`, `historical_rebalance.py`, `market_signals.py` | enriquecimiento, rebalanceo historico y senales de mercado |
| 3 | `incremental_simulation.py` | simulacion, comparadores, propuesta preferida, plan mensual, ejecucion |
| 4 | `incremental_backlog.py` | backlog operativo, decision executive, followup, adoption checklist |
| 5 | `incremental_planeacion.py` | `get_decision_engine_summary` y `get_planeacion_incremental_context` |

`selectors.py` quedo como fachada delgada (~570 lineas) que re-exporta los simbolos publicos para compatibilidad con vistas y tests existentes.

Las funciones de Zona 5 que dependian de funciones todavia en `selectors.py` (`get_macro_local_context`, `get_analytics_v2_dashboard_summary`, `get_portfolio_parking_feature_context`, `get_market_snapshot_history_feature_context`) usan lazy imports dentro del cuerpo de la funcion para evitar importaciones circulares.

### Riesgo de lazy imports

Los lazy imports son un patron aceptado en Django para ciclos de importacion. La penalizacion en performance es nula porque Python cachea modulos en `sys.modules` tras la primera carga.

Tests en `test_selectors.py` que antes parchaban `apps.dashboard.selectors.X` fueron actualizados al modulo real donde cada funcion vive, siguiendo la regla de mock "patch-where-it's-used".

---

## D-008 - Refactor transversal de modulos grandes en dashboard y core

**Fecha:** 2026-03-25
**Estado:** Implementado

### Contexto

Despues de la descomposicion inicial de `selectors.py`, todavia quedaban modulos grandes y con mezcla de responsabilidades tanto en `apps/dashboard` como en `apps/core/services`.

En particular, la capa incremental de `Planeacion`, los servicios de asignacion mensual, recomendaciones, contexto macro local y soporte de snapshot de mercado seguian acumulando:

- logica de orquestacion
- reglas de negocio
- builders de payload
- UI/plumbing para tests o wrappers publicos

Eso hacia mas costoso testear piezas chicas y obligaba a tocar archivos grandes para cambios menores.

### Decision

Cerrar una tanda acotada de refactor sobre diez modulos de mayor valor tecnico, extrayendo helpers cohesivos y manteniendo las fachadas publicas para compatibilidad con vistas, tests y puntos de `patch()`.

Modulos intervenidos en esta tanda:

- `apps/dashboard/incremental_simulation.py`
- `apps/dashboard/views.py`
- `apps/dashboard/incremental_comparators.py`
- `apps/dashboard/incremental_planeacion.py`
- `apps/dashboard/incremental_history_enrichment.py`
- `apps/dashboard/selectors.py`
- `apps/core/services/iol_historical_price_service.py`
- `apps/core/services/monthly_allocation_service.py`
- `apps/core/services/local_macro_series_service.py`
- `apps/core/services/recommendation_engine.py`

Modulos soporte creados o consolidados:

- `incremental_simulation_comparison.py`
- `dashboard_incremental_actions.py`
- `incremental_comparator_ui.py`
- `incremental_planeacion_context.py`
- `incremental_history_sources.py`
- `dashboard_overview.py`
- `iol_market_snapshot_support.py`
- `monthly_allocation_rules.py`
- `local_macro_context.py`
- `recommendation_signal_support.py`

### Criterio aplicado

- conservar contratos publicos
- mantener wrappers cuando los tests patchaban sobre la fachada original
- separar orquestacion de reglas o builders puros
- agregar tests directos al modulo extraido antes de considerar cerrado el corte

### Riesgo aceptado

Se acepta mantener algunas fachadas delgadas y re-exportaciones mientras sigan aportando compatibilidad con tests y puntos de integracion existentes.

El objetivo de esta tanda fue bajar acoplamiento y mejorar testabilidad sin introducir un cambio funcional visible ni reescribir consumidores en cascada.

---

## D-009 - Bootstrap local de `ParametroActivo` y market snapshot persistido como contrato operativo

**Fecha:** 2026-03-26
**Estado:** Implementado

### Contexto

En un entorno local nuevo, la app podia arrancar con datos patrimoniales reales pero sin `ParametroActivo`, porque esa metadata vive en la base local y no viaja entre computadoras por si sola.

Eso degradaba `Estrategia`, `Planeacion` y partes de `Analytics v2` a lecturas de `N/A`, porcentajes en cero o taxonomia incompleta aunque el portfolio estuviera correctamente sincronizado.

Ademas, el refresh de `market snapshot IOL` persistia observaciones en `IOLMarketSnapshotObservation`, pero la UI dependia demasiado del cache puntual en memoria. Si el proceso reiniciaba o el cache expiraba, la capa operativa podia volver a mostrar `Snapshot puntual pendiente` pese a tener observaciones ya guardadas en DB.

Finalmente, varias metricas numericas del dashboard (`covarianza`, `VaR`, `CVaR`, `volatilidad`, `tracking error`) seguian expuestas a `NaN` o `inf` en series de retornos, generando `RuntimeWarning` en la carga del home.

### Decision

Consolidar el contrato operativo de estas tres capas:

- `ParametroActivo` se bootstrappea con `python manage.py cargar_metadata`, que ahora soporta `--dry-run`, es idempotente y reporta `Creado`, `Actualizado` o `Sin cambios`
- el `market snapshot` puntual se considera persistencia reutilizable, no solo cache efimero: la UI puede reconstruir el payload desde `IOLMarketSnapshotObservation` cuando no haya cache en memoria
- los servicios cuantitativos principales sanitizan retornos no finitos antes de calcular dispersion o percentiles

### Efecto operativo

- un entorno local nuevo puede recuperar rapidamente taxonomia base sin carga manual fila por fila
- `Estrategia` deja de depender de que exista una DB historica copiada desde otra maquina
- la capa operativa puntual del dashboard sobrevive a reinicios del proceso mientras existan observaciones recientes persistidas
- desaparecen warnings numericos espurios durante la carga del home y la lectura de riesgo queda mas robusta frente a historia parcial

### Riesgo aceptado

El bootstrap de `ParametroActivo` sigue siendo una taxonomia inicial y puede requerir ajustes manuales finos para ciertos activos.

Tambien se acepta que `CotizacionDetalle` pueda devolver precio puntual sin puntas visibles; en ese caso la UI muestra `Sin libro visible` aunque el refresh haya sido correcto.

---

## D-010 - Historicos diarios hibridos: IOL tactico + yfinance para Equity/CEDEAR/ETF

**Fecha:** 2026-03-26
**Estado:** Implementado

### Contexto

El endpoint `seriehistorica` de IOL quedo correctamente integrado en el cliente, pero en pruebas reales mostro comportamiento remoto inestable para consumo productivo como fuente principal de historicos diarios.

Al mismo tiempo:

- `CotizacionDetalleMobile` y `CotizacionDetalle` ya resolvieron bien la capa tactica del momento
- `yfinance` mostro cobertura util para una parte relevante del universo accionario local
- los consumers cuantitativos ya dependen de `IOLHistoricalPriceSnapshot` como almacenamiento comun

### Decision

Adoptar una estrategia hibrida:

- mantener IOL como fuente principal de snapshot puntual, operabilidad y lectura tactica
- usar `yfinance` como fuente complementaria de historicos diarios para `Equity`, `CEDEAR` y `ETF`
- persistir ambos orígenes en `IOLHistoricalPriceSnapshot`, diferenciando con `source`
- hacer que `build_close_series()` pueda leer series historicas aun cuando la data disponible venga de `yfinance`

### Alcance

Cobertura esperada en esta etapa:

- `Equity`
- `CEDEAR`
- `ETF`

Fuera de alcance por ahora:

- bonos locales
- cauciones
- FCI / cash management
- cualquier instrumento cuya cobertura en Yahoo no sea confiable

### Riesgo aceptado

`yfinance` no reemplaza un proveedor oficial con SLA fuerte. Se acepta su uso solo como fuente complementaria para historicos diarios de activos accionarios mientras:

- siga mejorando cobertura real del portfolio
- no reemplace la capa tactica actual basada en IOL
- se mantenga trazabilidad explicita de fuente via `source="yfinance"`

---

## D-011 - Pausa de login IOL y cache de cotizaciones MEP

**Fecha:** 2027-01-01
**Estado:** Implementado

### Contexto

`Resumen` consulta `Cotizaciones/MEP/{simbolo}` por cada CEDEAR en cartera. Con credenciales invalidas, cada simbolo repetia el login, con riesgo de bloqueo de la cuenta. Con credenciales validas, las mismas consultas se repetian cada 60 segundos, al vencer el cache de selectors.

### Decision

- un login fallido deja el login en pausa: 15 minutos si IOL responde 4xx, 60 segundos ante errores de red o 5xx
- la pausa vive en el cache de Django y se identifica por credenciales, por lo que cambiarlas la deja sin efecto
- `IOLMEPService` corta el recorrido si no hay forma de autenticarse
- cada cotizacion MEP se cachea 15 minutos; los simbolos sin cotizacion, 5 minutos
- `apps/conftest.py` bloquea HTTP real y limpia el cache en cada test

### Riesgo aceptado

- la valuacion MEP puede tener hasta 15 minutos de atraso, aun despues de `Actualizar IOL`
- la primera carga sin cache sigue consultando los simbolos de a uno
- en `dev` el cache es por proceso: reiniciar el servidor o usar un comando de consola habilita un nuevo intento de login

---

## D-012 - Valuacion de dolares, cuenta de EE.UU. y FCI de inversion

**Fecha:** 2027-01-01
**Estado:** Implementado en `Resumen` y evolucion historica

### Contexto

Saldos y posiciones en dolares se sumaban como si fueran pesos. El total omitia la cuenta de Estados Unidos, que IOL no incluye en `totalEnPesos`. El total en dolares usaba la ultima cotizacion oficial guardada, sin importar su antiguedad, y el rendimiento real comparaba periodos distintos de cartera e inflacion.

### Decision

- el tipo de cambio es el que aplica IOL: `(totalEnPesos - cuentas en pesos) / cuentas en dolares locales`
- si no se puede deducir (menos de US$ 10 en cuentas locales o sin `totalEnPesos`), se usa el ultimo MEP guardado y, si no hay, el oficial
- la conversion ocurre al leer; la base conserva los valores originales de IOL
- el total suma la cuenta de Estados Unidos; sus titulos se muestran aparte porque no se sincroniza el detalle por activo
- `ADBAICA`, `IOLPORA` e `IOLDOLD` son FCI de inversion, no liquidez; la lista vive en `apps/core/services/fci_classification.py`
- el rendimiento real solo se informa con un cierre de diciembre (hasta 10 dias antes) e IPC del mismo anio con menos de 80 dias de atraso
- la evolucion historica usa solo la ultima sincronizacion de cada dia

### Riesgo aceptado

- riesgo, stress, escenarios, liquidez y atribucion leen posiciones crudas y todavia cuentan las posiciones en dolares como pesos
- la cuenta de Estados Unidos no participa en exposicion, concentracion ni rendimiento por activo
- los `PortfolioSnapshot` ya guardados conservan la clasificacion y el total anteriores
- IOL no informa depositos ni retiros en estos endpoints: la variacion anual del patrimonio los incluye

---

## D-013 - Alertas de Resumen evaluadas al abrir la pagina

**Fecha:** 2027-01-01
**Estado:** Implementado

### Contexto

`Resumen` solo mostraba alertas guardadas por la tarea periodica de Celery. Sin Celery, la tabla quedaba vacia y la pagina informaba un portafolio estable sin haber evaluado nada. La regla de perdida por activo nunca se habia implementado.

### Decision

- `Resumen` evalua `AlertsEngine` con los mismos datos que muestra la pagina; no escribe en la base
- la tarea de Celery sigue guardando el historial en `Alert`
- la regla de perdida avisa cuando una posicion invertida pierde mas de 20%
- `Resumen` nombra las posiciones sin `ParametroActivo`, que no suman a exposicion por pais ni sector

### Riesgo aceptado

- una alerta marcada como reconocida en la base se sigue mostrando mientras la regla se cumpla

---

## D-014 - Vigencia y moneda de los datos de Resumen

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- `Resumen` informa la fecha de la cartera y avisa si tiene 4 dias o mas
- avisa que series macro estan atrasadas: mas de 7 dias, u 80 para el IPC
- la caucion se descuenta de `Cash a liquidar`, porque IOL la informa tambien como saldo a 24 horas
- la exposicion suma 100%: se agrega el resto de paises, con lo que falte clasificar
- la evolucion muestra el ultimo anio con un eje de fechas real
- la actividad usa los ultimos 30 dias; `Planeacion` mantiene el mes calendario por su objetivo mensual
- dividendos, suscripciones y otras operaciones en dolares se convierten a pesos; como IOL no informa la moneda, se deduce del simbolo, el mercado o el fondo

### Riesgo aceptado

- las operaciones se convierten al tipo de cambio actual, no al del dia en que ocurrieron
- los saldos a liquidar que no son caucion siguen fuera del total modelado

---

## D-015 - Rediseno de Resumen

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- orden de la pagina: patrimonio, rendimiento y liquidez; evolucion y alertas; composicion y exposicion; actividad; macro
- los paneles de cotizaciones y parking ocupan una linea cuando no tienen datos
- verde y rojo quedan solo para ganancia y perdida; amarillo, para advertencias
- los nombres visibles cambian (`Patrimonio total`, `Cash en cuenta`, `FCI de liquidez`); las claves internas de los KPIs no
- `Generar Snapshot` pasa a llamarse `Guardar foto del dia` en esta pagina

---

## D-016 - Calculos y veredicto de Planeacion

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- las series de referencia no repiten la ultima variacion: un feriado rinde 0 y un hueco de mas de 7 dias queda sin dato
- el retorno esperado pide casi un anio de historia (200 ruedas o 40 semanas); si falta, usa 10% anual en dolares para acciones y 7% para bonos
- los retornos en dolares se pasan a pesos antes de descontar inflacion, suponiendo que el dolar sube lo que la inflacion local supera a la de Estados Unidos (2,5% anual)
- escenarios, stress, factores, retorno y riesgo valuan en pesos las posiciones en dolares
- `Desbalance` avisa si un activo explica mas de 25% del riesgo
- los datos macro de mas de 7 dias no se usan para clasificar el contexto, y se informa su fecha
- el aporte es editable, con un minimo de $400.000; si `contribucion_mensual` es menor, se usa el minimo
- veredicto: `No comprar este mes` si la compra sugerida no mejora la cartera en mas de 0,05 puntos, margen del redondeo; `No comprar todavia` si la mejora pero los datos macro estan atrasados
- el impacto mostrado es el de la compra sugerida, no el del plan completo

### Riesgo aceptado

- 10%, 7% y 2,5% son supuestos, no pronosticos: definen el orden entre acciones, bonos y liquidez cuando falta historia
- el veredicto compara contra la cartera actual, sin simular el aporte como liquidez
- los titulos de la cuenta de Estados Unidos no entran en el analisis: IOL no informa su detalle

---

## D-017 - Recomendaciones de compra y actualizacion de datos

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- `Indice global` incluye solo fondos de indice; los de paises emergentes quedan en su propio bloque
- los activos con el mismo puntaje se ordenan por el efecto de comprarlos sobre la cartera y, si persiste el empate, por menor posicion
- las compras se expresan en unidades enteras y el sobrante se reparte de a una unidad; los fondos se suscriben por monto
- un plan no repite un activo en dos bloques si hay alternativa
- las propuestas que cubren un solo bloque no compiten con las que usan todo el aporte
- sincronizar datos descarta el cache de la pagina, sin tocar la pausa de login ni las cotizaciones MEP
- MEP y CCL aceptan la serie historica de ArgentinaDatos ademas de un valor unico

### Riesgo aceptado

- solo se recomiendan activos que ya estan en cartera
- el precio por unidad es el de la ultima sincronizacion

---

## D-018 - Rediseno de Planeacion

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- la pagina abre con el aporte, el veredicto, la compra evaluada y su efecto; el resto queda en secciones cerradas
- una seccion se abre sola si la direccion apunta a ella o si se uso uno de sus filtros
- se quitaron los botones sin funcion (`Ejecutar decision`, `Postergar`), los avisos introductorios y las copias de la misma recomendacion
- Finviz y el seguimiento aparecen solo cuando tienen datos
- los textos se corrigen donde se generan; los codigos internos se conservan en los servicios y se traducen al mostrarlos (`planeacion_textos.py`)
- las variaciones se muestran con signo y en puntos
- vocabulario: `baseline` es plan de referencia, `backlog` es listado o pendientes, `score` es puntaje, `split` es reparto

### Riesgo aceptado

- las propuestas guardadas antes de este cambio conservan los textos con los que se guardaron
- las senales que genera Analytics v2 mantienen sus textos; se revisan junto con Analisis

---

## D-019 - Rediseno de Estrategia y objetivos unicos

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- el peor escenario es el de mayor perdida de todo el catalogo; antes se comparaban solo dos
- la fragilidad se informa para la prueba de estres con mayor perdida, no siempre para la crisis local
- los objetivos de liquidez y pais y el maximo por posicion salen de `PortfolioParameters`, igual que en Planeacion
- la comparacion con los objetivos y la composicion se miden sobre todo el patrimonio, con liquidez y cuenta de Estados Unidos
- los objetivos por sector siguen fijos en el codigo, se miden sobre lo invertido y avisan sobrantes y faltantes
- las posiciones y el cash en dolares se convierten a pesos en liquidez, estres, volatilidad, tracking error y Finviz
- se quitaron las introducciones, los datos repetidos de Resumen y las tarjetas sin datos

### Riesgo aceptado

- los escenarios no incluyen la cuenta de Estados Unidos ni el cash en cuenta
- `attribution_service` y `covariance_service` todavia usan posiciones en dolares sin convertir
- el ranking de activos y el reparto mensual de Planeacion siguen usando la crisis local como prueba de fragilidad

---

## D-020 - Cartera en una tabla y riesgo en una pagina

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- Cartera muestra todo el patrimonio en una tabla, con cash y cuenta de Estados Unidos; los pesos coinciden con Estrategia
- la tasa de la caucion se muestra como tasa: IOL la informa en el campo de variacion diaria
- los precios y costos se muestran en la moneda de la posicion; el valor y la ganancia, en pesos
- las cinco paginas de detalle de riesgo son secciones de Riesgo avanzado y sus rutas redirigen a cada una
- los codigos internos de advertencia no se muestran; la falta de precios historicos se explica con una frase
- los nombres y descripciones de escenarios se corrigen en los catalogos

### Riesgo aceptado

- sin precios historicos, el riesgo por activo usa una volatilidad fija por tipo

---

## D-021 - Evolucion reemplaza al Centro analitico

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- la pagina responde una sola pregunta: como cambio el patrimonio en pesos, descontada la inflacion y en dolares
- todos los calculos temporales parten de `patrimonio_history.build_patrimonio_series`, armada con los resumenes de cuenta
- las fotos guardadas con errores no se modifican: la del 19/03/2026 no tiene la liquidez y las anteriores suman dolares como pesos
- los dias se agrupan en hora argentina; un dia sin las posiciones necesarias para el total se descarta
- comprar o vender no es un aporte: el TWR ya no descuenta operaciones y se anualiza por dias calendario, desde 60 dias
- un salto de mas de 4 dias no cuenta como variacion diaria; la volatilidad pide 20 variaciones
- el benchmark se mide en pesos con el dolar oficial, acumula los dias intermedios y compara FCI y caucion con la BADLAR
- el information ratio usa el retorno activo anualizado
- la inflacion se mide con la UVA, que es diaria; el IPC llega con meses de demora
- la composicion queda solo en Estrategia y los bloques de Finviz aparecen solo si hay datos
- se mantiene la ruta `/analisis/`

### Riesgo aceptado

- IOL no informa aportes ni retiros: el cambio del patrimonio no es el rendimiento de las inversiones
- la atribucion por activo cuenta las compras como suba y usa posiciones en dolares sin convertir; no se muestra en pantalla
- la conversion usa el dolar oficial porque no hay historial de MEP

---

## D-022 - Importacion de movimientos y rendimiento sin aportes

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- IOL no informa aportes ni retiros por API: se importan desde la planilla que descarga el usuario, en `/operaciones/importar/`
- el lector reconoce las hojas por sus columnas; el archivo no se guarda y no se guardan bancos ni numero de cuenta
- primero se muestra la vista previa; al confirmar se crea solo lo que falta y nunca se modifica una operacion existente
- `OperacionIOL` se identifica por `numero`, igual que en la sincronizacion: una no duplica a la otra
- en operaciones en dolares IOL repite el numero en una fila en pesos, solo por gastos: se usa la fila en dolares
- cada importacion guarda el periodo que cubre; el rendimiento se mide solo dentro de un periodo cubierto sin huecos
- rendimiento por Dietz modificado; el real y el de dolares convierten cada flujo al valor de su dia
- los titulos transferidos se valuan con la foto de cartera mas cercana
- volatilidad, VaR y TWR descuentan los flujos importados

### Riesgo aceptado

- los flujos en dolares usan el dolar oficial
- si hay titulos transferidos sin precio, su valor figura como ganancia y se avisa en pantalla

---

## D-023 - Laboratorio pasa a ser Objetivos y simulador

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- la pagina edita los objetivos, el maximo por posicion y la tolerancia, y simula una compra o venta de un activo propio
- se quitan la optimizacion, el rebalanceo por JSON y el plan por perfil
- la simulacion usa los mismos objetivos y la misma cuenta que Estrategia; viaja por GET y no guarda nada
- se mantienen la ruta `/planeacion/laboratorio/` y su nombre

### Riesgo aceptado

- la simulacion no cuenta comisiones, impuestos ni el plazo de liquidacion
- `PortfolioSimulator` y sus endpoints se borraron despues (D-042)

---

## D-024 - Ops pasa a ser Estado de los datos

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- una tabla dice hasta que dia llega cada dato, donde se usa y como actualizarlo; se mantiene la ruta `/ops/`
- abrir la pagina no consulta servicios externos
- un dato viejo consultado hace poco figura como "sin novedades de la fuente", no como atrasado
- los precios del mercado estan al dia solo si tienen menos de 7 dias; antes alcanzaba con que hubiera dos
- el control de integridad suma los titulos de la cuenta de EE.UU.
- `actualizar_todo` reune IOL, macro y mercado; corre desde la pagina o como tarea diaria de Windows, sin Redis ni Celery
- Evolucion mide en dolares con el MEP si cubre todo el periodo; si no, con el oficial
- las series macro se guardan en bloque, porque las fuentes mandan todo el historial en cada consulta

### Riesgo aceptado

- el plan gratuito de Alpha Vantage trae unas 100 ruedas: un hueco mas largo no se recupera
- la comparacion con el mercado sigue usando el dolar oficial

---

## D-025 - El riesgo por activo sale de precios reales

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- `sync_precios_activos` baja los precios de la cartera: CEDEAR y acciones de Yahoo (`SIMBOLO.BA`), bonos de IOL. Entra en `actualizar_todo`
- a Yahoo solo se le mandan simbolos. Un dia sin volumen se descarta: Yahoo repite el precio de activos que no sigue (por ejemplo DISN), y esos se piden a IOL
- tambien se pide a IOL lo que Yahoo tenga con menos de 60 ruedas (por ejemplo XLV y VIST, con un solo dia)
- se pide un anio la primera vez y despues lo nuevo. A IOL se le pide la serie `sinAjustar`: con `ajustada` responde una lista vacia
- en los bonos AL, AE y GD se descartan las ruedas cercanas al 9 de enero y al 9 de julio: el precio baja por la renta y la amortizacion que pagan
- la volatilidad usa variaciones del precio en pesos, no del monto: antes una compra contaba como suba. Hacen falta 60 ruedas
- se descartan las variaciones de 50% o mas hacia arriba, o su equivalente hacia abajo: son cambios de ratio
- los fondos en dolares usan el MEP; los demas, su cuota guardada en cada sincronizacion cuando junten 60 ruedas
- el riesgo conjunto usa la correlacion de los precios si al menos 70% de lo invertido tiene volatilidad medida
- un activo sin precios no sale de la cuenta: entra con volatilidad fija por tipo y correlacion promedio, y la pagina lo marca como "estimada"
- Evolucion y Estrategia siguen midiendo solo con el historial propio; no lo reemplazan por la cartera actual con precios viejos
- las fechas del historico de IOL van sin hora: con hora respondia 400 siempre

### Riesgo aceptado

- la volatilidad del MEP no cuenta lo que se mueva el fondo en dolares
- los cupones de otros bonos (BPOC7 paga en abril y octubre) cuentan como variacion: son de 2% a 4%
- IOL no incluye el ultimo dia pedido: sus precios llegan hasta la rueda anterior
- un cambio de ratio chico (menos de 1,5 a 1) cuenta como variacion
- el optimizador de la API sigue usando el monto valorizado

---

## D-026 - Ganancia por activo sin contar compras ni ventas

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- ganancia = valor final - valor inicial - compras + ventas + cobros (dividendos, rentas y amortizaciones), en pesos; lo operado en dolares usa el MEP del dia
- se mide entre dos dias con posiciones guardadas y solo si hay movimientos importados. Incluye lo vendido y lo vencido
- Evolucion la muestra por periodo. "Caucion, dolares y otros" es la diferencia con la ganancia total de la pagina, no un calculo propio
- comprar un bono en pesos y venderlo el mismo dia en dolares (o al reves) es comprar dolares: esa parte no cuenta en el bono
- AL30C y AL30D son AL30; los cobros "SIMBOLO US$" son del activo. Si la API no informa la moneda, se deduce del simbolo o del mercado
- si las operaciones no explican el cambio de cantidad, la pagina avisa. Un split no hace falta registrarlo
- Cartera sigue mostrando la ganancia de IOL desde la compra. En los fondos en dolares se mide en pesos con el costo de cada compra; si faltan operaciones, queda la de IOL
- `AttributionService` (solo API) usa el mismo calculo; antes una compra contaba como ganancia y un vencimiento como perdida

### Riesgo aceptado

- la cuenta de EE.UU. va en una sola linea: no se guarda el detalle por titulo
- el valor de las posiciones en dolares usa el tipo de cambio que aplica IOL, mas bajo que el MEP, para sumar igual que el patrimonio
- el porcentaje es sobre lo que habia mas lo comprado, sin ponderar por dias
- comprar y vender el mismo bono el mismo dia en monedas distintas siempre se toma como compra de dolares

---

## D-027 - Todo al MEP y ganancia desde el principio

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- los dolares valen el MEP del dia en toda la app; si falta (mas de 7 dias), el cambio que aplica IOL; si no, el ultimo guardado. Reemplaza lo decidido en D-012
- el total que informa IOL se corrige: a los dolares que ya sumo a su cambio se les agrega la diferencia con el MEP
- la comparacion con el mercado usa el MEP, o el oficial si el MEP no cubre el periodo
- Evolucion agrega "Desde el principio": con todos los movimientos importados no hacen falta posiciones viejas. Mide en pesos, en dolares y descontada la inflacion (UVA), llevando cada movimiento a la unidad de su dia
- se muestra solo si los titulos que las operaciones no explican valen menos del 5% de la cartera
- se ordena por lo que se gano sobre la inflacion: en pesos siempre gana lo mas viejo
- el importador guarda las cauciones y las suscripciones primarias. El interes de una caucion es lo devuelto menos lo colocado, el dia que se liquida
- los titulos transferidos se valuan con el precio mas cercano, de una foto o de una compra

### Riesgo aceptado

- el total no coincide con el de la web de IOL
- las importaciones hechas antes de esta version no tienen cauciones: hay que volver a subir las planillas
- las comisiones no se descuentan de cada activo: quedan en "otros" (cambio en D-035)
- las cauciones en dolares no suman intereses
- si falta importar justo la mitad de los titulos de un activo, parece un split 2 a 1 y no se avisa

---

## D-028 - Ganancia por mes y por año

**Fecha:** 2027-01-01
**Estado:** Implementado

### Decision

- Evolucion muestra la ganancia de cada mes y de cada anio en pesos, en dolares MEP y descontada la inflacion. Solo si se puede medir "Desde el principio" (D-027): los meses suman lo mismo que esa tabla, activo por activo
- lo que habia a fin de cada mes sale de las operaciones; su valor, de los precios historicos. No hacen falta posiciones viejas
- sin precio cercano se interpola entre los dos conocidos (precios, operaciones y posiciones guardadas). El mes se marca "estimado" si eso supera el 25% de la cartera; un anio, solo si pasa al empezar o al terminar
- lo operado antes de un split se pasa a titulos de hoy. Los precios se comparan con lo que se pago: asi se reconocen los bonos (cotizan cada 100), los splits sin corregir y los precios de otro instrumento, que no se usan
- la cuenta de EE.UU. va en una linea, con sus titulos reconstruidos desde las operaciones
- en dolares y descontada la inflacion, a las cauciones se les resta lo que perdio la plata colocada
- `sync_iol_historical_prices --desde-inicio` baja una vez los precios de todo lo operado: Yahoo y, si no alcanza, IOL. No repite lo guardado. `actualizar_todo` mantiene lo que se tiene hoy, incluida la cuenta de EE.UU.
- los precios de mas de un anio no cuentan para saber si alcanza el historial de riesgo

### Riesgo aceptado

- los fondos no tienen precios historicos: entre dos valores conocidos suben parejo
- letras y bonos vencidos pueden no estar en IOL; quedan estimados
- no incluye el cambio de valor de la plata sin invertir ni lo que costo pasar pesos a dolares
- con mas de un split en el mismo activo no se corrige y la pagina avisa que faltan operaciones

---

## D-029 - Escenarios de crisis sobre todo el patrimonio y en dolares

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- los escenarios y la fragilidad se calculan sobre todo el patrimonio: portafolio, efectivo y cuenta de EE.UU. El resto de los analisis sigue mirando solo el portafolio
- cada resultado se muestra en pesos y en dolares. La peor crisis, la fragilidad y el "peor escenario" de Planeación se eligen en dolares: en pesos, una devaluacion parece ganancia
- en una devaluacion sube con el dolar todo lo que cotiza en dolares: CEDEARs de cualquier pais, bonos argentinos soberanos y corporativos, fondos y efectivo en dolares. Bajan 8% las acciones locales, los bonos CER y los fondos en pesos
- los fondos en dolares no caen en una crisis argentina ni de emergentes
- Latinoamerica y China cuentan como mercados emergentes
- los fondos comunes dejan de contar como liquidez, salvo los de cash management
- cuando una crisis junta dos golpes, el segundo se aplica sobre lo que dejo el primero: -30% y +20% dan -16%, no -10%

### Riesgo aceptado

- los porcentajes son supuestos fijos por tipo de activo: dos acciones de EE.UU. caen lo mismo aunque una sea mas volatil
- no se sabe que tiene adentro cada fondo: los de pesos caen 25% en una crisis argentina
- la cuenta de EE.UU. va como una sola posicion en acciones de EE.UU.

---

## D-030 - El ranking de candidatos usa la peor crisis de la cartera

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- cada candidato suma o resta hasta 2 puntos segun lo que caeria en la peor crisis de la cartera (D-029), comparado con lo que caeria la cartera: comprar lo que cae menos achica la perdida
- la caida que el escenario le da a cada tipo de activo se reparte segun la volatilidad de cada uno, entre la mitad y una vez y media. Si la volatilidad es estimada, queda la del escenario
- se sacan los descuentos fijos por estar entre los cinco que mas pierden en una crisis argentina o tecnologica: castigaban las posiciones grandes, no las riesgosas
- el efecto de la compra en toda la cartera sigue resolviendo los empates

### Riesgo aceptado

- la volatilidad no distingue si un activo cae junto con la bolsa o por motivos propios
- el reparto por volatilidad se usa solo para ordenar candidatos; Riesgo avanzado sigue mostrando la misma caida para todo un tipo de activo

---

## D-031 - Los objetivos deciden a donde va el aporte mensual

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- el aporte va primero a los grupos que estan fuera de rango por falta. Con todo en rango, o si sobra aporte, se reparte segun lo que le falta a cada grupo una vez sumado el aporte
- un grupo que supera su objetivo por mas de la tolerancia no recibe nada
- los puntos por señales solo eligen entre los bloques de un mismo grupo. Un motivo que llega por dos fuentes cuenta una vez, con el mayor peso
- liquidez es caucion, efectivo y fondos de liquidez. Si todo el aporte va ahi, Planeación dice cuanto dejar en caucion en lugar de sugerir una compra
- Europa cuenta junto con EE.UU.: el grupo se llama "EE.UU. y Europa" en Estrategia, Objetivos y Planeación
- un plan cargado a mano se evalua igual, aunque no siga los objetivos

### Riesgo aceptado

- Argentina y emergentes tienen un solo bloque: si les falta, reciben aporte aunque las señales de riesgo esten en contra. La compra igual tiene que mejorar la cartera para que Planeación diga "Comprar"
- sin cartera cargada se usa el reparto anterior, por puntos

---

## D-032 - El retorno esperado usa referencias de largo plazo

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- se calcula sobre todo el patrimonio, por grupos. Cada uno tiene su referencia:
  - acciones, CEDEARs y cuenta de EE.UU.: bolsa de EE.UU. con dividendos desde el primer dato guardado, con 10 anios como minimo
  - bonos argentinos en dolares: 4% mas la mitad del riesgo pais. La otra mitad compensa la chance de que no paguen
  - bonos CER: inflacion mas 5%
  - fondos en pesos: igual a la inflacion. Fondos en dolares: 3% en dolares
  - caucion, letras y bonos a tasa fija en pesos: lo que rindieron las cauciones de los ultimos 90 dias, renovadas todo el anio. Sin cauciones recientes, BADLAR
- antes se usaban los ultimos 12 meses de la bolsa y de un fondo de bonos emergentes: con la misma cartera, el numero cambiaba varios puntos de un mes a otro
- se muestra primero el retorno sobre la inflacion: en pesos es casi todo inflacion
- los supuestos fijos estan en `ParametrosBenchmark.EXPECTED_RETURN_ASSUMPTIONS`

### Riesgo aceptado

- supone que el dolar sube casi a la par de la inflacion. Si sube menos, lo que esta en dolares rinde menos; la pagina lo avisa
- todas las acciones usan la bolsa de EE.UU., tambien las argentinas y las de emergentes
- no se sabe en que invierte cada fondo

---

## D-033 - La volatilidad sale de los precios y de las ganancias por mes

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- Estrategia muestra la misma volatilidad que Riesgo avanzado: la de la cartera de hoy, sobre lo invertido, con los precios del ultimo anio. Nombra los activos con volatilidad estimada
- Evolucion mide lo que paso: la variacion mensual del patrimonio en los ultimos 12 meses completos, sin aportes ni retiros, en pesos y en dolares. Muestra tambien el peor mes
- el valor al empezar cada mes se calcula hacia atras desde el patrimonio de hoy, restando lo ganado y lo aportado
- el resultado segun el riesgo (Sharpe) usa esos 12 meses contra la BADLAR
- sin 12 meses completos, o si en alguno falta el precio de muchos activos, dice "Falta historial" y por que
- antes las dos paginas necesitaban 20 dias habiles seguidos sincronizados

### Riesgo aceptado

- 12 datos dan una idea, no un valor exacto
- las variaciones mensuales no muestran caidas que se recuperaron dentro del mes
- lo que cambian de valor los dolares en cuenta no esta en la ganancia de cada mes, asi que el valor inicial es aproximado

---

## D-034 - Evolucion compara la cartera con lo que se podria haber comprado

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- una tabla compara la cartera con el CEDEAR de SPY, la tasa BADLAR y la inflacion, en los mismos 12 meses que la volatilidad (D-033)
- la bolsa de EE.UU. es el precio local del CEDEAR, no SPY pasado a pesos con el MEP: los CEDEARs siguen al contado con liqui y los dos dolares no suben igual
- los dividendos salen de la serie semanal de SPY (precio ajustado sobre precio de cierre). La diaria puede tener huecos
- los precios del CEDEAR de SPY se bajan con los de la cartera, aunque no se lo tenga. Si no cubren los 12 meses, se completan
- si falta un precio a menos de 7 dias de un fin de mes, esa fila dice "Faltan precios" y las demas se muestran igual
- reemplaza a la mezcla de SPY, bonos emergentes y BADLAR, que pedia 20 dias seguidos sincronizados. La API conserva esa cuenta

### Riesgo aceptado

- no descuenta impuestos ni comisiones de las alternativas

---

## D-035 - Los gastos se descuentan de la ganancia de cada activo

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- el importador guarda comision, IVA y derechos de cada operacion en `aranceles_ars` y `aranceles_usd`. En una operacion ya guardada solo los completa si no los tenia
- el monto operado sigue siendo sin gastos: de ahi sale el precio por titulo
- se guarda solo lo que no esta dentro del monto: los cobros llegan netos, salvo las filas que son unicamente el gasto. Una suscripcion primaria sin detalle tambien incluye el suyo
- la ganancia de cada activo, por periodo, desde el principio y por mes, resta los gastos del dia en que se pagaron
- lo que costo pasar pesos a dolares con un bono queda en "otros": no es un resultado del bono
- los intereses de las cauciones ya llegan netos
- las operaciones que entran por la sincronizacion no traen gastos. Evolucion avisa cuantas faltan hasta importar la planilla

### Riesgo aceptado

- el porcentaje de ganancia es sobre lo comprado sin gastos
- la ganancia que muestra Cartera es la que informa IOL y no cambia

---

## D-036 - Los objetivos por sector se editan en Laboratorio

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- los cuatro objetivos por sector se guardan en `PortfolioParameters`, con los mismos valores iniciales que tenia el codigo. Reemplaza lo que decia D-019
- pueden sumar menos de 100%, pero no mas. Un objetivo vacio es un sector sin objetivo; cero es un objetivo
- usan la misma tolerancia que los objetivos de la cartera, hacia arriba y hacia abajo. Antes eran 5 puntos de mas y 3 de menos
- salud cuenta como defensivo, igual que en Planeacion. Finanzas no: la regla anterior no coincidia con ningun sector cargado
- Estrategia muestra los cuatro sectores, lo que sobra o falta en pesos y cuanto de lo invertido no tiene objetivo

### Riesgo aceptado

- son una referencia: Planeacion no los usa para repartir el aporte mensual, porque pueden contradecir los objetivos de pais y liquidez

---

## D-037 - Los titulos recibidos como pago se guardan con su cantidad

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- IOL informa un split y un dividendo en titulos igual: un pago sin plata, con la cantidad de titulos que entro. El importador la guarda en `cantidad_operada` y la completa en los pagos ya guardados
- esos titulos explican la tenencia y entran sin costo: no cambian la ganancia total
- en la ganancia por mes, si multiplican la tenencia son un split y corrigen lo anterior; si no, son un dividendo que suma en el mes en que llego
- en un pago con plata la cantidad no se usa: seria la tenencia que lo genero
- sin ese dato, el split se sigue deduciendo de la cantidad final

### Riesgo aceptado

- un dividendo en titulos que justo multiplique la tenencia por 1,5, 2, 2,5... se toma como split

---

## D-038 - Las crisis miran que tiene adentro cada fondo de IOL

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- `fund_mix.py` guarda la composicion de `IOLPORA` e `IOLDOLD` segun su ficha publica, con la fecha. Corrige lo que decia D-029 para esos dos fondos
- en cada escenario el fondo cambia como sus partes: CEDEARs, acciones argentinas, bonos en dolares, bonos en pesos y efectivo
- `IOLDOLD` tiene bonos argentinos en dolares cortos: cae un tercio que uno largo, 10% en una crisis argentina. Antes no caia
- la volatilidad de `IOLPORA` es 11%, la de sus ultimos 12 rendimientos mensuales, hasta que haya 60 ruedas propias
- `ADBAICA` no cambia: en 2026 rindio lo mismo que la inflacion, como supone la app, y no hay una ficha actual

### Riesgo aceptado

- el tercio es un criterio, no un dato
- `IOLPORA` cambia seguido lo que tiene: hay que actualizar la tabla a mano con cada ficha
- por pais y por sector los fondos siguen contando como argentinos

---

## D-039 - El cash a liquidar suma al patrimonio y los huecos del historial se ven

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- el cash a liquidar, en pesos y en dolares, suma al patrimonio y a la liquidez en todas las paginas, con su propia linea en Composicion y en Cartera. Antes una venta bajaba el total en pesos hasta liquidarse, pero no el total en dolares
- IOL informa la caucion tambien como saldo a liquidar: se descuenta si, al compararlo con el total de IOL, estaba contada dos veces
- en los graficos de Resumen y Estrategia, mas de `MAX_DAILY_GAP_DAYS` (4) dias sin datos se dibujan punteados y sin relleno, con las fechas al lado
- Resumen muestra la ganancia de lo que hay en cartera hoy. El rendimiento por periodo, sin aportes ni retiros, queda solo en Evolucion
- desde la sexta, las alertas se abren con un boton. Hoy no aparece: hay cinco reglas y cada una da una alerta como maximo

### Riesgo aceptado

- `PortfolioSnapshot` no guarda el cash a liquidar en un campo: el control de integridad lo calcula desde el resumen de cuenta del dia

---

## D-040 - Planeacion muestra como quedan los objetivos con el aporte

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- la tabla sigue lo que dice la pagina: si recomienda comprar, suma cada compra al pais del activo y el resto a la liquidez; si no, todo el aporte va a la liquidez
- usa el mismo calculo que Estrategia (`build_objetivos`), con el aporte sumado al patrimonio
- en Cartera, la variacion del dia en el celular y la tasa de la caucion se ven junto al nombre, sin abrir la fila

### Riesgo aceptado

- una compra sin clasificar cambia el total, pero no suma a ningun bloque

---

## D-041 - El optimizador de la API usa precios

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- `optimizer/risk-parity/` y `optimizer/markowitz/` calculan con `get_retornos_activos`, como Riesgo avanzado. Antes usaban el valor de cada posicion: una compra parecia una suba
- cada activo necesita 60 ruedas. Los que no llegan quedan afuera del reparto y se informan en `sin_historial` y `warning`; si no llega ninguno, se reparte en partes iguales, con aviso
- los errores de la API se registran con el nombre de la vista que fallo; 24 tenian el de otra

### Riesgo aceptado

- el rendimiento esperado de Markowitz sigue siendo el promedio pasado: sirve para comparar, no para predecir

---

## D-042 - Se borran la API de simulacion y el resumen tecnico

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- se borran `PortfolioSimulator` y `simulation/purchase/`, `simulation/sale/` y `simulation/rebalance/`: ninguna pagina los usaba. Laboratorio sigue con `IncrementalPortfolioSimulator`
- se borra `PipelineObservabilityService`: Estado de los datos usa `get_estado_datos`

### Riesgo aceptado

- un programa externo que llamara a esas direcciones ahora recibe un 404
- `HistoricalCoverageHealthService` y `ArgentinaDatosClient.fetch_status` quedan sin uso en la app

---

## D-043 - Operaciones muestra cada monto en su moneda

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- la tabla va primero, con filtros por activo, tipo y fechas que se mantienen al cambiar de pagina
- los totales separan pesos y dolares. Si IOL no informa la moneda, se deduce con `is_usd_operation`, ahora en `operaciones_iol/moneda.py`
- un pago sin importe dice por que: son los gastos de un cobro, la baja de un bono que vencio o titulos recibidos
- el costo que usa Planeacion se mide solo con operaciones en pesos: antes sumaba las dos monedas
- se quitan los filtros por pais y estado, y los bloques de cobertura y ejecucion

### Riesgo aceptado

- el estado de una operacion se ve solo si no esta terminada

---

## D-044 - Resumen muestra el patrimonio desde la primera operacion

**Fecha:** 2027-01-02
**Estado:** Implementado

### Decision

- la app guarda el patrimonio de cada dia desde marzo de 2026. Los cierres de mes anteriores, y los que faltan despues, se calculan: titulos a su precio, mas la plata en cuenta que dejan los movimientos (`patrimonio_reconstruido.py`)
- un dia con foto guardada usa la foto; los calculados se distinguen en el grafico
- se puede ver en pesos, dolares o pesos de hoy (UVA), desde el principio o el ultimo anio
- tambien muestra lo ingresado (aportes menos retiros, cada uno al valor de su dia) y la ganancia, que es la diferencia. Siempre es la acumulada desde el principio, tambien en el ultimo anio
- si lo calculado difiere mas de 5% de la ultima foto comparable, falta importar algo y queda el grafico anterior
- solo se usa en Resumen: riesgo y rendimiento siguen con las fotos

### Riesgo aceptado

- sin precio historico, como en los fondos, el valor se estima entre los dos precios conocidos mas cercanos

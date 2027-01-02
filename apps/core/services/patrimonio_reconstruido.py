"""Patrimonio desde la primera operacion importada, tambien antes de que la app guardara fotos diarias.

Cada fin de mes se calcula: los titulos que habia, a su precio, mas la plata en cuenta que dejan los
movimientos. Los dias con una foto guardada usan la foto.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Callable, Dict

import numpy as np
import pandas as pd
from django.db.models import F
from django.db.models.functions import Coalesce

from apps.core.services.flujos_externos import get_cobertura
from apps.core.services.ganancias_activos import leer_historia, nivel_del_dia
from apps.core.services.ganancias_mensuales import get_cortes, valuar_activos
from apps.core.services.patrimonio_history import dia_local
from apps.operaciones_iol.models import FlujoExterno, MovimientoCaucion, OperacionIOL
from apps.operaciones_iol.moneda import get_usd_symbols, is_usd_operation

# Diferencia con la ultima foto comparable a partir de la cual falta importar algo y no se muestra lo calculado.
MAXIMA_DIFERENCIA = 0.05


def get_patrimonio_desde_inicio(fotos: pd.Series) -> Dict | None:
    """Une lo calculado con las `fotos` (patrimonio en pesos por dia). None si los movimientos no alcanzan."""
    if fotos.empty:
        return None
    reales = {momento.date(): float(valor) for momento, valor in fotos.items()}
    hasta = max(reales)
    historia, cobertura = leer_historia(hasta), get_cobertura(con_cauciones=True)
    if not historia or not cobertura or cobertura[0] > historia["primero"]:
        return None

    dolar = historia["unidades"]["dolares"]
    fin_de_mes = [dia for dia in get_cortes(historia["primero"], hasta)[1:-1] if dia <= cobertura[1]]
    comparables = [dia for dia in reales if dia <= cobertura[1]]
    if not comparables:
        return None
    # `valuar_activos` necesita que el ultimo corte sea el de la foto de la que sale la historia.
    cortes = sorted({*fin_de_mes, *comparables, hasta})
    activos, _ = valuar_activos(historia, cortes, hasta)
    titulos = np.sum([activo["valores"] for activo in activos.values()], axis=0)
    saldos = _get_saldos(cortes)
    calculados = {}
    for dia, valor, pesos, dolares in zip(cortes, titulos, saldos["ARS"], saldos["USD"]):
        nivel = nivel_del_dia(dolar, dia)
        if nivel:
            calculados[dia] = float(valor + pesos + dolares * nivel)

    ultima = max(comparables)
    if ultima not in calculados or abs(calculados[ultima] / reales[ultima] - 1) > MAXIMA_DIFERENCIA:
        return None
    serie = {**{dia: calculados[dia] for dia in fin_de_mes if calculados.get(dia, 0) > 0}, **reales}
    dias = sorted(serie)
    uva = historia["unidades"]["real"]
    return {
        "fechas": [dia.isoformat() for dia in dias],
        "calculado": [dia not in reales for dia in dias],
        "primera_foto": min(reales),
        "pesos": _medir(serie, historia["flujos"], lambda dia: 1.0),
        "dolares": _medir(serie, historia["flujos"], lambda dia: nivel_del_dia(dolar, dia)),
        "pesos_de_hoy": _medir(serie, historia["flujos"], lambda dia: nivel_del_dia(uva, dia), nivel_del_dia(uva, hasta)),
    }


def _medir(
    serie: Dict[date, float], flujos: list[Dict], get_nivel: Callable[[date], float | None], actual: float | None = 1.0
) -> Dict[str, list]:
    """Patrimonio e ingresado (aportes menos retiros, acumulados) en una unidad. Cada flujo, al valor de su dia.

    Lo ingresado queda en None desde el primer flujo que no se puede valuar.
    """

    def pasar(monto: float | None, dia: date) -> float | None:
        nivel = get_nivel(dia)
        return None if monto is None or not nivel or not actual else monto / nivel * actual

    pendientes = sorted(flujos, key=lambda flujo: flujo["fecha"])
    patrimonio, ingresado, acumulado = [], [], 0.0
    for dia in sorted(serie):
        while pendientes and pendientes[0]["fecha"] <= dia:
            flujo = pendientes.pop(0)
            monto = pasar(flujo["monto"], flujo["fecha"])
            acumulado = None if acumulado is None or monto is None else acumulado + monto
        valor = pasar(serie[dia], dia)
        patrimonio.append(None if valor is None else round(valor, 2))
        ingresado.append(None if acumulado is None else round(acumulado, 2))
    return {"patrimonio": patrimonio, "ingresado": ingresado}


def _get_saldos(cortes: list[date]) -> Dict[str, list[float]]:
    """Plata en cuenta en cada corte, por moneda. La caucion cuenta como plata: se suma solo el interes."""
    cambios = {"ARS": defaultdict(float), "USD": defaultdict(float)}
    usd_symbols = get_usd_symbols()
    operaciones = OperacionIOL.objects.filter(estado__iexact="terminada").annotate(
        fecha=Coalesce(F("fecha_operada"), F("fecha_orden"))
    )
    for operacion in operaciones:
        dia = dia_local(operacion.fecha)
        sale = operacion.tipo.lower().startswith(("compra", "suscrip"))
        moneda = "USD" if is_usd_operation(operacion, usd_symbols) else "ARS"
        cambios[moneda][dia] += (-1 if sale else 1) * float(operacion.monto_operado or 0)
        cambios["ARS"][dia] -= float(operacion.aranceles_ars or 0)
        cambios["USD"][dia] -= float(operacion.aranceles_usd or 0)
    for flujo in FlujoExterno.objects.filter(monto__isnull=False):
        signo = 1 if flujo.tipo == FlujoExterno.Tipo.APORTE else -1
        cambios[flujo.moneda][flujo.fecha] += signo * float(flujo.monto)
    colocado = {
        item.numero: item.monto for item in MovimientoCaucion.objects.filter(tipo=MovimientoCaucion.Tipo.COLOCACION)
    }
    for item in MovimientoCaucion.objects.filter(tipo=MovimientoCaucion.Tipo.LIQUIDACION, numero__in=colocado):
        cambios[item.moneda][item.fecha] += float(item.monto - colocado[item.numero])
    return {
        moneda: [sum(monto for dia, monto in por_dia.items() if dia <= corte) for corte in cortes]
        for moneda, por_dia in cambios.items()
    }

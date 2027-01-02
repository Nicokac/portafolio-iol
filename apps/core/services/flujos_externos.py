"""Aportes y retiros importados desde la planilla de IOL, para separarlos de lo que rinde la cartera."""
from __future__ import annotations

from datetime import date, timedelta
from math import exp, log
from typing import Dict, List

import pandas as pd
from django.utils import timezone

from apps.core.services.account_valuation import normalize_currency
from apps.core.services.dolar_history import get_dolar
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos, MovimientoCaucion, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

_SALIDAS = {FlujoExterno.Tipo.RETIRO, FlujoExterno.Tipo.TITULOS_ENVIADOS}


def get_cobertura(con_cauciones: bool = False) -> tuple[date, date] | None:
    """Ultimo periodo continuo con movimientos importados."""
    cobertura = None
    importaciones = ImportacionMovimientos.objects.all()
    if con_cauciones:
        importaciones = importaciones.filter(con_cauciones=True)
    for desde, hasta in importaciones.order_by("desde", "hasta").values_list("desde", "hasta"):
        if cobertura and desde <= cobertura[1] + timedelta(days=1):
            cobertura = (cobertura[0], max(cobertura[1], hasta))
        else:
            cobertura = (desde, hasta)
    return cobertura


def get_flujos(desde: date, hasta: date) -> List[Dict]:
    """Flujos posteriores a `desde`, en pesos del dia y negativos si salen. `monto` es None si no se puede valuar."""
    flujos = []
    for flujo in FlujoExterno.objects.filter(fecha__gt=desde, fecha__lte=hasta).order_by("fecha", "id"):
        monto = float(flujo.monto) if flujo.monto is not None else _valor_titulos(flujo)
        if monto is not None and flujo.monto is not None and flujo.moneda == "USD":
            monto = _a_pesos(monto, flujo.fecha)
        if monto is not None and flujo.tipo in _SALIDAS:
            monto = -monto
        flujos.append(
            {
                "fecha": flujo.fecha,
                "tipo": flujo.tipo,
                "simbolo": flujo.simbolo,
                "monto": monto,
                "cantidad": float(flujo.cantidad or 0),
            }
        )
    return flujos


def get_intereses_caucion(desde: date, hasta: date) -> float | None:
    """Intereses, en pesos, de las cauciones liquidadas despues de `desde`. None si falta importar alguna."""
    cauciones = get_cauciones(desde, hasta)
    return None if cauciones is None else sum(item["devuelto"] - item["colocado"] for item in cauciones)


def get_cauciones(desde: date, hasta: date) -> List[Dict] | None:
    """Cauciones en pesos liquidadas despues de `desde`. None si falta importar alguna."""
    cobertura = get_cobertura(con_cauciones=True)
    if not cobertura or cobertura[0] > desde + timedelta(days=1):
        return None
    liquidaciones = MovimientoCaucion.objects.filter(
        tipo=MovimientoCaucion.Tipo.LIQUIDACION, fecha__gt=desde, fecha__lte=hasta, moneda="ARS"
    )
    colocaciones = {
        item.numero: item for item in MovimientoCaucion.objects.filter(tipo=MovimientoCaucion.Tipo.COLOCACION)
    }
    # Sin la colocacion no se sabe cuanto fue interes.
    return [
        {
            "colocada": colocaciones[item.numero].fecha,
            "colocado": float(colocaciones[item.numero].monto),
            "liquidada": item.fecha,
            "devuelto": float(item.monto),
        }
        for item in liquidaciones
        if item.numero in colocaciones
    ]


def get_tasa_caucion(dias: int = 90) -> float | None:
    """Rendimiento anual de las cauciones de los ultimos `dias`, renovadas todo el anio. None si no hay recientes."""
    hoy = timezone.localdate()
    cauciones = [
        item
        for item in get_cauciones(hoy - timedelta(days=dias), hoy) or []
        if item["liquidada"] > item["colocada"] and item["colocado"] > 0 and item["devuelto"] > 0
    ]
    if not cauciones:
        return None
    # Pesa mas la que tuvo mas plata y mas dias.
    crecimiento = sum(item["colocado"] * log(item["devuelto"] / item["colocado"]) for item in cauciones)
    plata_por_dia = sum(item["colocado"] * (item["liquidada"] - item["colocada"]).days for item in cauciones)
    return (exp(crecimiento / plata_por_dia * 365) - 1) * 100.0


def get_flujos_por_fecha(fechas: pd.DatetimeIndex) -> pd.Series:
    """Flujo neto entre cada fecha y la anterior, en pesos."""
    netos = pd.Series(0.0, index=fechas)
    if len(fechas) < 2:
        return netos
    for flujo in get_flujos(fechas[0].date(), fechas[-1].date()):
        netos.iloc[fechas.searchsorted(pd.Timestamp(flujo["fecha"]))] += flujo["monto"] or 0
    return netos


def _valor_titulos(flujo: FlujoExterno) -> float | None:
    """Usa el valor por unidad mas cercano a la transferencia: de una foto de cartera o de una compra."""
    fotos = ActivoPortafolioSnapshot.objects.filter(simbolo=flujo.simbolo, cantidad__gt=0, valorizado__gt=0)
    posterior = fotos.filter(fecha_extraccion__date__gte=flujo.fecha).order_by("fecha_extraccion").first()
    anterior = fotos.filter(fecha_extraccion__date__lt=flujo.fecha).order_by("-fecha_extraccion").first()
    candidatas = [
        (foto.fecha_extraccion.date(), foto.valorizado / foto.cantidad, foto.moneda)
        for foto in (posterior, anterior)
        if foto
    ]
    compras = OperacionIOL.objects.filter(
        simbolo=flujo.simbolo, tipo__istartswith="compra", estado__iexact="terminada", fecha_operada__isnull=False,
        moneda__in=("ARS", "peso_Argentino"), cantidad_operada__gt=0, monto_operado__gt=0,
    )  # fmt: skip
    candidatas += [
        (compra.fecha_operada.date(), compra.monto_operado / compra.cantidad_operada, compra.moneda) for compra in compras
    ]
    if not candidatas or not flujo.cantidad:
        return None
    _, por_unidad, moneda = min(candidatas, key=lambda item: abs((item[0] - flujo.fecha).days))
    valor = float(por_unidad * flujo.cantidad)
    return _a_pesos(valor, flujo.fecha) if normalize_currency(moneda) == "USD" else valor


def _a_pesos(monto: float, fecha: date) -> float | None:
    cotizaciones = get_dolar(fecha, fecha)["serie"]
    return monto * float(cotizaciones.iloc[-1]) if len(cotizaciones) else None

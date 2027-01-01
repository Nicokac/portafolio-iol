"""Aportes y retiros importados desde la planilla de IOL, para separarlos de lo que rinde la cartera."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List

import pandas as pd

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.account_valuation import normalize_currency
from apps.operaciones_iol.models import FlujoExterno, ImportacionMovimientos
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

ANTIGUEDAD_MAXIMA_DOLAR_DIAS = 7
_SALIDAS = {FlujoExterno.Tipo.RETIRO, FlujoExterno.Tipo.TITULOS_ENVIADOS}


def get_cobertura() -> tuple[date, date] | None:
    """Ultimo periodo continuo con movimientos importados."""
    cobertura = None
    for desde, hasta in ImportacionMovimientos.objects.order_by("desde", "hasta").values_list("desde", "hasta"):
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
        flujos.append({"fecha": flujo.fecha, "tipo": flujo.tipo, "simbolo": flujo.simbolo, "monto": monto})
    return flujos


def get_flujos_por_fecha(fechas: pd.DatetimeIndex) -> pd.Series:
    """Flujo neto entre cada fecha y la anterior, en pesos."""
    netos = pd.Series(0.0, index=fechas)
    if len(fechas) < 2:
        return netos
    for flujo in get_flujos(fechas[0].date(), fechas[-1].date()):
        netos.iloc[fechas.searchsorted(pd.Timestamp(flujo["fecha"]))] += flujo["monto"] or 0
    return netos


def _valor_titulos(flujo: FlujoExterno) -> float | None:
    """Usa el valor por unidad de la foto de cartera mas cercana a la transferencia."""
    fotos = ActivoPortafolioSnapshot.objects.filter(simbolo=flujo.simbolo, cantidad__gt=0, valorizado__gt=0)
    posterior = fotos.filter(fecha_extraccion__date__gte=flujo.fecha).order_by("fecha_extraccion").first()
    anterior = fotos.filter(fecha_extraccion__date__lt=flujo.fecha).order_by("-fecha_extraccion").first()
    candidatas = [foto for foto in (posterior, anterior) if foto]
    if not candidatas or not flujo.cantidad:
        return None
    foto = min(candidatas, key=lambda item: abs((item.fecha_extraccion.date() - flujo.fecha).days))
    valor = float(foto.valorizado / foto.cantidad * flujo.cantidad)
    return _a_pesos(valor, flujo.fecha) if normalize_currency(foto.moneda) == "USD" else valor


def _a_pesos(monto: float, fecha: date) -> float | None:
    cotizacion = (
        MacroSeriesSnapshot.objects.filter(
            series_key="usdars_oficial",
            fecha__lte=fecha,
            fecha__gte=fecha - timedelta(days=ANTIGUEDAD_MAXIMA_DOLAR_DIAS),
        )
        .order_by("-fecha")
        .values_list("value", flat=True)
        .first()
    )
    return monto * float(cotizacion) if cotizacion else None

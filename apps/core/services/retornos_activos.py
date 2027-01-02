"""Variaciones diarias en pesos de cada activo.

Salen del precio y no del monto que se tiene, asi una compra no cuenta como suba.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Iterable

import pandas as pd
from django.db.models import FloatField
from django.db.models.functions import Cast, TruncDate
from django.utils import timezone

from apps.core.models import IOLHistoricalPriceSnapshot
from apps.core.services.account_valuation import normalize_currency
from apps.core.services.dolar_history import get_dolar
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

DIAS_HISTORIAL = 365
# Con menos ruedas (unos tres meses) la volatilidad de un activo es ruido.
MIN_RUEDAS = 60
# Un precio que sube 50% o mas en una rueda, o cae lo equivalente, es un cambio de ratio y no una variacion.
FACTOR_MAXIMO = 1.5
# Entre dos precios mas separados que un feriado largo ya no hay una variacion diaria.
MAX_DIAS_ENTRE_PRECIOS = 7
_TIPO_FONDO = "FondoComundeInversion"
# Bonos del canje de 2020: todos pagan renta y amortizacion el 9 de enero y el 9 de julio.
_BONO_CANJE = re.compile(r"^(AL|AE|GD)\d{2}[CD]?$")


def get_retornos_activos(simbolos: Iterable[str], dias: int = DIAS_HISTORIAL) -> pd.DataFrame:
    """Una columna por activo con al menos `MIN_RUEDAS` variaciones; los demas no aparecen.

    Usa la primera fuente que alcance: precios historicos, precios guardados en cada
    sincronizacion y, para los fondos en dolares, el dolar.
    """
    hasta = timezone.localdate()
    desde = hasta - timedelta(days=dias)
    pendientes = set(simbolos)
    retornos: dict[str, pd.Series] = {}
    fondos_en_dolares = _get_fondos_en_dolares(pendientes)

    def agregar(simbolo: str, precios: pd.Series) -> None:
        variaciones = _sin_dias_de_pago(simbolo, calcular_variaciones(precios))
        if len(variaciones) >= MIN_RUEDAS and variaciones.std() > 0:
            retornos[simbolo] = variaciones
            pendientes.discard(simbolo)

    for simbolo, precios in get_precios_historicos(pendientes, desde).items():
        agregar(simbolo, precios)

    dolar = get_dolar(desde, hasta)["serie"] if fondos_en_dolares else pd.Series(dtype=float)
    for simbolo, precios in _get_precios_sincronizados(pendientes, desde).items():
        if simbolo in fondos_en_dolares:
            precios = precios * dolar.reindex(precios.index, method="ffill")
        agregar(simbolo, precios)
    for simbolo in fondos_en_dolares & pendientes:
        agregar(simbolo, dolar)

    return pd.DataFrame(retornos).sort_index()


def calcular_variaciones(precios: pd.Series) -> pd.Series:
    """Variacion entre ruedas consecutivas, sin fines de semana, huecos ni cambios de ratio."""
    precios = precios.dropna()
    precios = precios[(precios > 0) & (precios.index.dayofweek < 5)].sort_index()
    if len(precios) < 2:
        return pd.Series(dtype=float)
    factor = precios / precios.shift(1)
    dias = precios.index.to_series().diff().dt.days
    validas = (dias <= MAX_DIAS_ENTRE_PRECIOS) & factor.between(1 / FACTOR_MAXIMO, FACTOR_MAXIMO, inclusive="neither")
    return (factor - 1)[validas]


def sin_cambios_de_ratio(precios: pd.Series) -> pd.Series:
    """Los mismos precios, llevados al ratio de hoy."""
    factor = precios / precios.shift(1)
    saltos = factor.where(~factor.between(1 / FACTOR_MAXIMO, FACTOR_MAXIMO, inclusive="neither"), 1).fillna(1)
    return precios * saltos.iloc[::-1].cumprod().iloc[::-1].shift(-1, fill_value=1)


def _sin_dias_de_pago(simbolo: str, variaciones: pd.Series) -> pd.Series:
    """El precio del bono baja por lo que pago: el 8/7/2026 GD30 cayo 13% sin que nadie perdiera plata."""
    if variaciones.empty or not _BONO_CANJE.match(simbolo):
        return variaciones
    cerca = pd.Series(False, index=variaciones.index)
    for anio in range(variaciones.index[0].year, variaciones.index[-1].year + 1):
        for mes in (1, 7):
            pago = pd.Timestamp(anio, mes, 9)
            cerca |= (cerca.index >= pago - pd.Timedelta(days=4)) & (cerca.index <= pago + pd.Timedelta(days=2))
    return variaciones[~cerca]


def get_precios_historicos(simbolos: set[str], desde: date) -> dict[str, pd.Series]:
    """Cierres en el mercado local, de la fuente con mas datos."""
    # Como numero comun: convertir miles de filas a Decimal demora la pagina.
    filas = pd.DataFrame(
        IOLHistoricalPriceSnapshot.objects.filter(simbolo__in=simbolos, fecha__gte=desde)
        .order_by()
        .annotate(cierre=Cast("close", FloatField()))
        .values_list("simbolo", "mercado", "source", "fecha", "cierre"),
        columns=["simbolo", "mercado", "source", "fecha", "cierre"],
    )
    if filas.empty:
        return {}
    # Solo el mercado local: los precios de EE.UU. estan en dolares y son de otro instrumento.
    filas = filas[filas["mercado"].str.upper() == "BCBA"]
    precios: dict[str, pd.Series] = {}
    for (simbolo, _), grupo in filas.groupby(["simbolo", "source"]):
        # Dos fuentes no se mezclan: ajustan distinto los cambios de ratio.
        if len(grupo) > len(precios.get(simbolo, ())):
            precios[simbolo] = _to_serie(grupo["fecha"], grupo["cierre"])
    return precios


def _get_precios_sincronizados(simbolos: set[str], desde: date) -> dict[str, pd.Series]:
    """El ultimo precio de cada dia. Es la unica fuente para los fondos."""
    filas = (
        ActivoPortafolioSnapshot.objects.filter(simbolo__in=simbolos, fecha_extraccion__date__gte=desde)
        .annotate(dia=TruncDate("fecha_extraccion"))
        .order_by("fecha_extraccion")
        .values_list("simbolo", "dia", "ultimo_precio")
    )
    por_simbolo: dict[str, dict] = {}
    for simbolo, dia, precio in filas:
        por_simbolo.setdefault(simbolo, {})[dia] = precio
    return {simbolo: _to_serie(list(dias), list(dias.values())) for simbolo, dias in por_simbolo.items()}


def _get_fondos_en_dolares(simbolos: set[str]) -> set[str]:
    filas = ActivoPortafolioSnapshot.objects.filter(simbolo__in=simbolos, tipo=_TIPO_FONDO)
    return {
        simbolo
        for simbolo, moneda in filas.order_by().values_list("simbolo", "moneda").distinct()
        if normalize_currency(moneda) == "USD"
    }


def _to_serie(fechas, valores) -> pd.Series:
    return pd.Series([float(valor or 0) for valor in valores], index=pd.to_datetime(list(fechas))).sort_index()

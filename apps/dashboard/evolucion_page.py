"""Datos de Evolucion: como cambio el patrimonio frente a la inflacion y al dolar."""
from datetime import date
from typing import Dict, List

import pandas as pd

PERIODOS = (7, 30, 90, 180, 365)
# Margen para aceptar un dato cercano al inicio de cada periodo.
TOLERANCIA_MINIMA_DIAS = 2
TOLERANCIA_RELATIVA = 0.1
# Antiguedad maxima de un dato de inflacion o dolar para usarlo en una fecha.
ANTIGUEDAD_MAXIMA_DIAS = 7
# Parte de los dias que necesita precio real de SPY para mostrar la comparacion.
COBERTURA_MINIMA_MERCADO = 0.8


def build_evolucion_page(
    *,
    patrimonio: pd.Series,
    uva: pd.Series,
    dolar: pd.Series,
    volatilidad: Dict,
    mercado: Dict,
    mercado_hasta: date | None,
    dias_requeridos: int,
) -> Dict:
    page = {
        "tiene_datos": len(patrimonio) >= 2,
        "metricas": _build_metricas(volatilidad, mercado, mercado_hasta, dias_requeridos),
    }
    if not page["tiene_datos"]:
        return page

    filas = {dias: _build_periodo(patrimonio, uva, dolar, dias) for dias in PERIODOS}
    page.update(
        total=_build_cambio(patrimonio, uva, dolar, patrimonio.index[0]),
        observaciones=len(patrimonio),
        periodos=[{"dias": dias, **fila} for dias, fila in filas.items() if fila],
        periodos_sin_datos=[dias for dias, fila in filas.items() if not fila],
        grafico=_build_grafico(patrimonio, uva, dolar),
    )
    return page


def _build_cambio(patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series, desde: pd.Timestamp) -> Dict:
    hasta = patrimonio.index[-1]
    inicial, final = float(patrimonio.loc[desde]), float(patrimonio.iloc[-1])
    inflacion = _ratio(uva, desde, hasta)
    suba_dolar = _ratio(dolar, desde, hasta)
    return {
        "desde": desde.date(),
        "hasta": hasta.date(),
        "inicial": inicial,
        "final": final,
        "monto": final - inicial,
        "pct": (final / inicial - 1) * 100,
        # El monto real esta en pesos de hoy.
        "monto_real": final - inicial * inflacion if inflacion else None,
        "pct_real": (final / inicial / inflacion - 1) * 100 if inflacion else None,
        "inflacion": (inflacion - 1) * 100 if inflacion else None,
        "pct_dolar": (final / inicial / suba_dolar - 1) * 100 if suba_dolar else None,
        "inicial_dolar": inicial / _nivel(dolar, desde) if suba_dolar else None,
        "final_dolar": final / _nivel(dolar, hasta) if suba_dolar else None,
    }


def _build_periodo(patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series, dias: int) -> Dict | None:
    objetivo = patrimonio.index[-1] - pd.Timedelta(days=dias)
    distancia = pd.Series(abs((patrimonio.index[:-1] - objetivo).days), index=patrimonio.index[:-1])
    if distancia.min() > max(TOLERANCIA_MINIMA_DIAS, dias * TOLERANCIA_RELATIVA):
        return None
    return _build_cambio(patrimonio, uva, dolar, distancia.idxmin())


def _build_grafico(patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series) -> Dict:
    """Las referencias son continuas (un punto por semana); el patrimonio, solo los dias con dato."""
    desde, hasta = patrimonio.index[0], patrimonio.index[-1]
    fechas = pd.date_range(desde, hasta, freq="7D").union(patrimonio.index)
    return {
        "patrimonio": _puntos(patrimonio.items()),
        "inflacion": _referencia(uva, fechas, float(patrimonio.iloc[0])),
        "dolar": _referencia(dolar, fechas, float(patrimonio.iloc[0])),
    }


def _referencia(serie: pd.Series, fechas: pd.DatetimeIndex, inicial: float) -> List[Dict]:
    base = _nivel(serie, fechas[0])
    if not base:
        return []
    niveles = ((fecha, _nivel(serie, fecha)) for fecha in fechas)
    return _puntos((fecha, inicial * nivel / base) for fecha, nivel in niveles if nivel)


def _puntos(pares) -> List[Dict]:
    return [{"fecha": fecha.date().isoformat(), "valor": round(float(valor), 2)} for fecha, valor in pares]


def _nivel(serie: pd.Series, fecha: pd.Timestamp) -> float | None:
    posicion = serie.index.searchsorted(fecha, side="right") - 1
    if posicion < 0 or (fecha - serie.index[posicion]).days > ANTIGUEDAD_MAXIMA_DIAS:
        return None
    return float(serie.iloc[posicion]) or None


def _ratio(serie: pd.Series, desde: pd.Timestamp, hasta: pd.Timestamp) -> float | None:
    inicial, final = _nivel(serie, desde), _nivel(serie, hasta)
    return final / inicial if inicial and final else None


def _build_metricas(volatilidad: Dict, mercado: Dict, mercado_hasta: date | None, dias_requeridos: int) -> Dict:
    dias = int(volatilidad.get("observations") or 0)
    dias_mercado = int(mercado.get("observations") or 0)
    dias_con_precio = int(mercado.get("benchmark_observations") or 0)
    mercado_lista = (
        mercado.get("tracking_error_annualized") is not None
        and dias_mercado >= dias_requeridos
        and dias_con_precio >= dias_mercado * COBERTURA_MINIMA_MERCADO
    )
    return {
        "dias": dias,
        "dias_requeridos": dias_requeridos,
        "volatilidad": volatilidad.get("annualized_volatility"),
        "sharpe": volatilidad.get("sharpe_ratio_badlar"),
        "mercado_lista": mercado_lista,
        "mercado_cartera": mercado.get("portfolio_return_period") if mercado_lista else None,
        "mercado_referencia": mercado.get("benchmark_return_period") if mercado_lista else None,
        "mercado_distancia": mercado.get("tracking_error_annualized") if mercado_lista else None,
        "mercado_hasta": mercado_hasta,
    }

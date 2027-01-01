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
# Dias que puede haber entre el ultimo movimiento importado y la ultima foto del patrimonio.
MARGEN_COBERTURA_DIAS = 7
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
    dolar_nombre: str = "oficial",
    flujos: List[Dict] | None = None,
    cobertura: tuple[date, date] | None = None,
) -> Dict:
    page = {
        "tiene_datos": len(patrimonio) >= 2,
        "metricas": _build_metricas(volatilidad, mercado, mercado_hasta, dias_requeridos),
        "dolar_nombre": dolar_nombre,
        "cobertura_hasta": cobertura[1] if cobertura else None,
    }
    if not page["tiene_datos"]:
        return page

    # El rendimiento solo se puede medir donde se sabe si hubo aportes o retiros.
    medido = _recortar_a_cobertura(patrimonio, cobertura)
    es_rendimiento = len(medido) >= 2
    if not es_rendimiento:
        medido = patrimonio
    flujos = flujos or []
    usados = [flujo for flujo in flujos if flujo["monto"] is not None] if es_rendimiento else []

    filas = {dias: _build_periodo(medido, uva, dolar, usados, dias) for dias in PERIODOS}
    page.update(
        es_rendimiento=es_rendimiento,
        # Hay datos de patrimonio mas nuevos que los movimientos importados.
        falta_importar=es_rendimiento and medido.index[-1] < patrimonio.index[-1],
        flujos_sin_valuar=sorted({flujo["simbolo"] for flujo in flujos if flujo["monto"] is None}),
        total=_build_cambio(medido, uva, dolar, usados, medido.index[0]),
        observaciones=len(patrimonio),
        periodos=[{"dias": dias, **fila} for dias, fila in filas.items() if fila],
        periodos_sin_datos=[dias for dias, fila in filas.items() if not fila],
        grafico=_build_grafico(medido, uva, dolar, usados),
    )
    return page


def _recortar_a_cobertura(patrimonio: pd.Series, cobertura: tuple[date, date] | None) -> pd.Series:
    if not cobertura:
        return patrimonio.iloc[:0]
    desde = pd.Timestamp(cobertura[0]) - pd.Timedelta(days=1)
    hasta = pd.Timestamp(cobertura[1]) + pd.Timedelta(days=MARGEN_COBERTURA_DIAS)
    return patrimonio.loc[desde:hasta]


def _build_cambio(
    patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series, flujos: List[Dict], desde: pd.Timestamp
) -> Dict:
    hasta = patrimonio.index[-1]
    inicial, final = float(patrimonio.loc[desde]), float(patrimonio.iloc[-1])
    del_periodo = [
        (pd.Timestamp(flujo["fecha"]), flujo["monto"])
        for flujo in flujos
        if desde < pd.Timestamp(flujo["fecha"]) <= hasta
    ]
    pesos = _medir(inicial, final, del_periodo, desde, hasta)
    real = _medir(inicial, final, del_periodo, desde, hasta, uva)
    dolares = _medir(inicial, final, del_periodo, desde, hasta, dolar)
    inflacion = _ratio(uva, desde, hasta)
    suba_dolar = _ratio(dolar, desde, hasta)
    return {
        "desde": desde.date(),
        "hasta": hasta.date(),
        "inicial": inicial,
        "final": final,
        "aportes": sum(monto for _, monto in del_periodo if monto > 0),
        "retiros": -sum(monto for _, monto in del_periodo if monto < 0),
        "monto": pesos["ganancia"],
        "pct": pesos["pct"],
        # El monto real esta en pesos de hoy.
        "monto_real": real["ganancia"] * _nivel(uva, hasta) if real else None,
        "pct_real": real["pct"] if real else None,
        "inflacion": (inflacion - 1) * 100 if inflacion else None,
        "monto_dolar": dolares["ganancia"] if dolares else None,
        "pct_dolar": dolares["pct"] if dolares else None,
        "inicial_dolar": inicial / _nivel(dolar, desde) if suba_dolar else None,
        "final_dolar": final / _nivel(dolar, hasta) if suba_dolar else None,
    }


def _medir(
    inicial: float,
    final: float,
    flujos: List[tuple],
    desde: pd.Timestamp,
    hasta: pd.Timestamp,
    unidad: pd.Series | None = None,
) -> Dict | None:
    """Ganancia y rendimiento (Dietz modificado: cada flujo pesa segun los dias que estuvo invertido).

    Con `unidad` (UVA o dolar), cada monto se convierte al valor de su dia antes de medir.
    """

    def convertir(monto: float, fecha: pd.Timestamp) -> float | None:
        if unidad is None:
            return monto
        nivel = _nivel(unidad, fecha)
        return monto / nivel if nivel else None

    inicial, final = convertir(inicial, desde), convertir(final, hasta)
    convertidos = [(convertir(monto, fecha), fecha) for fecha, monto in flujos]
    if inicial is None or final is None or any(monto is None for monto, _ in convertidos):
        return None
    dias = (hasta - desde).days
    ganancia = final - inicial - sum(monto for monto, _ in convertidos)
    invertido = inicial + sum(monto * (hasta - fecha).days / dias for monto, fecha in convertidos)
    return {"ganancia": ganancia, "pct": ganancia / invertido * 100 if invertido > 0 else None}


def _build_periodo(
    patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series, flujos: List[Dict], dias: int
) -> Dict | None:
    objetivo = patrimonio.index[-1] - pd.Timedelta(days=dias)
    distancia = pd.Series(abs((patrimonio.index[:-1] - objetivo).days), index=patrimonio.index[:-1])
    if distancia.min() > max(TOLERANCIA_MINIMA_DIAS, dias * TOLERANCIA_RELATIVA):
        return None
    return _build_cambio(patrimonio, uva, dolar, flujos, distancia.idxmin())


def _build_grafico(patrimonio: pd.Series, uva: pd.Series, dolar: pd.Series, flujos: List[Dict]) -> Dict:
    """Las referencias son continuas (un punto por semana); el patrimonio, solo los dias con dato."""
    desde, hasta = patrimonio.index[0], patrimonio.index[-1]
    fechas = pd.date_range(desde, hasta, freq="7D").union(patrimonio.index)
    return {
        "patrimonio": _puntos(patrimonio.items()),
        "inflacion": _referencia(uva, fechas, float(patrimonio.iloc[0]), flujos),
        "dolar": _referencia(dolar, fechas, float(patrimonio.iloc[0]), flujos),
    }


def _referencia(serie: pd.Series, fechas: pd.DatetimeIndex, inicial: float, flujos: List[Dict]) -> List[Dict]:
    """Lo que valdria el patrimonio inicial, con los mismos aportes y retiros, si solo siguiera a la serie."""
    base = _nivel(serie, fechas[0])
    if not base:
        return []
    pendientes = [
        (fecha, flujo["monto"], _nivel(serie, fecha))
        for flujo in flujos
        if fechas[0] < (fecha := pd.Timestamp(flujo["fecha"])) <= fechas[-1]
    ]
    if any(not nivel for _, _, nivel in pendientes):
        return []
    puntos = []
    for fecha in fechas:
        nivel = _nivel(serie, fecha)
        if nivel:
            unidades = inicial / base + sum(monto / compra for dia, monto, compra in pendientes if dia <= fecha)
            puntos.append((fecha, unidades * nivel))
    return _puntos(puntos)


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
        # Con precios viejos de la cartera actual no es el rendimiento que tuvo.
        and not mercado.get("fallback_source")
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

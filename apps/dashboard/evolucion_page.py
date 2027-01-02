"""Datos de Evolucion: como cambio el patrimonio frente a la inflacion y al dolar."""
from datetime import date
from math import prod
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
MESES_RIESGO = 12


def build_evolucion_page(
    *,
    patrimonio: pd.Series,
    uva: pd.Series,
    dolar: pd.Series,
    dolar_nombre: str = "oficial",
    flujos: List[Dict] | None = None,
    cobertura: tuple[date, date] | None = None,
) -> Dict:
    page = {
        "tiene_datos": len(patrimonio) >= 2,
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


def build_riesgo_mensual(
    meses: List[Dict] | None,
    final: float,
    flujos: List[Dict],
    *,
    dolar: pd.Series,
    badlar: pd.Series,
    uva: pd.Series,
    spy: pd.Series,
    dividendos: pd.Series,
) -> Dict:
    """Cuanto vario el patrimonio de un mes a otro en los ultimos 12 meses completos.

    `meses` son las ganancias por mes y `final`, el patrimonio al cierre del ultimo. El valor al empezar cada
    mes sale de ir hacia atras: lo que habia al final, menos lo ganado y lo aportado. Si no se puede medir,
    `falta` dice por que.
    """
    if not meses:
        return {"falta": "movimientos"}
    filas = []
    for mes in reversed(meses):
        desde = pd.Timestamp(mes["mes"]) - pd.Timedelta(days=1)
        hasta = pd.Timestamp(mes["hasta"])
        del_mes = [flujo for flujo in flujos if desde < pd.Timestamp(flujo["fecha"]) <= hasta]
        inicial = final - mes["ganancia"] - sum(flujo["monto"] or 0 for flujo in del_mes)
        if inicial <= 0:
            break
        # El mes en curso todavia no esta completo.
        if hasta.is_month_end:
            filas.append(
                {"mes": mes, "flujos": del_mes, "desde": desde, "hasta": hasta, "inicial": inicial, "final": final}
            )
        final = inicial
        if len(filas) == MESES_RIESGO:
            break
    if len(filas) < MESES_RIESGO:
        return {"falta": "meses", "meses": len(filas)}
    if any(fila["mes"]["estimado_al_inicio"] or fila["mes"]["estimado_al_final"] for fila in filas):
        return {"falta": "precios"}
    if any(flujo["monto"] is None for fila in filas for flujo in fila["flujos"]):
        return {"falta": "aportes"}

    pesos, dolares = _resumir(_rendimientos(filas)), _resumir(_rendimientos(filas, dolar))
    tasa = _rendimientos_tasa(filas, badlar)
    return {
        "falta": None,
        "desde": filas[-1]["mes"]["mes"],
        "hasta": filas[0]["mes"]["mes"],
        "pesos": pesos,
        "dolares": dolares,
        "sharpe": (
            (pesos["promedio"] - float(tasa.mean())) * 12 / pesos["volatilidad"]
            if pesos and pesos["volatilidad"] and tasa is not None
            else None
        ),
        "opciones": [
            {"clave": "cartera", "pesos": pesos, "dolares": dolares},
            _build_opcion("spy", _rendimientos_serie(filas, spy, dividendos), filas, dolar),
            _build_opcion("tasa", tasa, filas, dolar),
            {"clave": "inflacion", "pesos": _resumir(_rendimientos_serie(filas, uva)), "dolares": None},
        ],
    }


def _rendimientos(filas: List[Dict], unidad: pd.Series | None = None) -> pd.Series | None:
    """Rendimiento de la cartera en cada mes, en porcentaje."""
    rendimientos = []
    for fila in filas:
        flujos = [(pd.Timestamp(flujo["fecha"]), flujo["monto"]) for flujo in fila["flujos"]]
        medida = _medir(fila["inicial"], fila["final"], flujos, fila["desde"], fila["hasta"], unidad)
        rendimientos.append(medida["pct"] if medida else None)
    return _por_mes(filas, rendimientos)


def _rendimientos_serie(filas: List[Dict], *niveles: pd.Series) -> pd.Series | None:
    """Lo que subio en cada mes algo que vale el producto de esos niveles."""
    rendimientos = []
    for fila in filas:
        ratios = [_ratio(nivel, fila["desde"], fila["hasta"]) for nivel in niveles]
        rendimientos.append((prod(ratios) - 1) * 100 if all(ratios) else None)
    return _por_mes(filas, rendimientos)


def _rendimientos_tasa(filas: List[Dict], tasa: pd.Series) -> pd.Series | None:
    rendimientos = []
    for fila in filas:
        del_mes = tasa[(tasa.index > fila["desde"]) & (tasa.index <= fila["hasta"])]
        dias = (fila["hasta"] - fila["desde"]).days
        rendimientos.append(float(del_mes.mean()) / 365 * dias if len(del_mes) else None)
    return _por_mes(filas, rendimientos)


def _por_mes(filas: List[Dict], rendimientos: List[float | None]) -> pd.Series | None:
    """Con un solo mes sin dato no hay un anio que comparar."""
    if None in rendimientos:
        return None
    return pd.Series(rendimientos, index=[fila["mes"]["mes"] for fila in filas], dtype=float)


def _build_opcion(clave: str, pesos: pd.Series | None, filas: List[Dict], dolar: pd.Series) -> Dict:
    suba_dolar = _rendimientos_serie(filas, dolar)
    en_dolares = None
    if pesos is not None and suba_dolar is not None:
        en_dolares = ((1 + pesos / 100) / (1 + suba_dolar / 100) - 1) * 100
    return {"clave": clave, "pesos": _resumir(pesos), "dolares": _resumir(en_dolares)}


def _resumir(rendimientos: pd.Series | None) -> Dict | None:
    """Lo acumulado en el periodo, la volatilidad anual y el peor mes, en porcentaje."""
    if rendimientos is None:
        return None
    return {
        "acumulado": (float((1 + rendimientos / 100).prod()) - 1) * 100,
        "volatilidad": float(rendimientos.std()) * 12**0.5,
        "promedio": float(rendimientos.mean()),
        "peor": float(rendimientos.min()),
        "peor_mes": rendimientos.idxmin(),
    }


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

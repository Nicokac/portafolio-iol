"""Cuanto se gano en cada mes: lo que valia al final, menos lo que valia al principio y lo que se puso.

Lo que habia a fin de cada mes sale de las operaciones, y su valor, de los precios historicos. Si falta un
precio se estima entre los dos mas cercanos: cambia el reparto entre meses, nunca la suma.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List

import numpy as np
import pandas as pd
from django.db.models import FloatField
from django.db.models.functions import Cast

from apps.core.models import IOLHistoricalPriceSnapshot
from apps.core.services.account_valuation import normalize_currency
from apps.core.services.flujos_externos import get_cauciones
from apps.core.services.ganancias_activos import (
    TOLERANCIA_CANTIDAD,
    buscar_splits,
    es_razon_de_split,
    leer_historia,
    nivel_del_dia,
    separar_compras_de_dolares,
)
from apps.core.services.patrimonio_history import dia_local, get_titulos_eeuu_ars
from apps.core.services.retornos_activos import FACTOR_MAXIMO, MAX_DIAS_ENTRE_PRECIOS
from apps.operaciones_iol.models import FlujoExterno, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot

EEUU = "EE.UU."
UNIDADES = ("ganancia", "ganancia_dolares", "ganancia_real")
# Parte del valor con precio estimado a partir de la cual el mes se marca. Los fondos no publican precios
# historicos, pero suben parejo: una cartera con pocos fondos no alcanza a marcarse.
MAXIMO_ESTIMADO = 0.25


def get_ganancias_mensuales(hasta: date) -> List[Dict] | None:
    """Un elemento por mes, del primero al ultimo, con la ganancia de cada activo en cada unidad."""
    historia = leer_historia(hasta)
    if not historia:
        return None
    unidades = historia["unidades"]
    cortes = _get_cortes(historia["primero"], hasta)
    activos, estimados = _valuar_activos(historia, cortes, hasta)
    filas = {simbolo: _medir_meses(item, cortes, hasta, unidades) for simbolo, item in activos.items()}
    cauciones = get_cauciones(historia["antes_de_todo"], hasta) or []
    total_valores = np.sum([item["valores"] for item in activos.values()], axis=0)

    meses = []
    for i, corte in enumerate(cortes[1:], start=1):
        del_mes = [{"simbolo": simbolo, **meses_activo[i - 1]} for simbolo, meses_activo in filas.items()]
        del_mes = [fila for fila in del_mes if any(fila[unidad] for unidad in UNIDADES)]
        caucion = _medir_cauciones(
            [item for item in cauciones if cortes[i - 1] < item["liquidada"] <= corte], hasta, unidades
        )
        meses.append(
            {
                "mes": corte.replace(day=1),
                "hasta": corte,
                "activos": del_mes,
                "caucion": caucion,
                "estimado_al_inicio": _es_estimado(estimados[i - 1], total_valores[i - 1]),
                "estimado_al_final": _es_estimado(estimados[i], total_valores[i]),
                **{unidad: _sumar([*del_mes, caucion], unidad) for unidad in UNIDADES},
            }
        )
    return meses


def get_precios_necesarios(hasta: date) -> List[Dict]:
    """Que precios hacen falta: los de cada titulo desde la primera operacion hasta que se vendio, o hasta hoy."""
    historia = leer_historia(hasta)
    if not historia:
        return []
    tipos = dict(ActivoPortafolioSnapshot.objects.order_by("fecha_extraccion").values_list("simbolo", "tipo"))
    mercados = dict(OperacionIOL.objects.order_by("fecha_orden").values_list("simbolo", "mercado"))
    fechas = defaultdict(list)
    for item in historia["movimientos"]:
        if item.clase != "cobro" or item.cantidad:
            fechas[(item.simbolo, item.en_eeuu)].append((dia_local(item.momento), item))
    for flujo in historia["flujos"]:
        if flujo["simbolo"]:
            fechas[(flujo["simbolo"], False)].append((flujo["fecha"], None))
    pedidos = []
    for (simbolo, en_eeuu), operaciones in sorted(fechas.items()):
        cantidad = sum(item.cambio for _, item in operaciones if item)
        sigue = cantidad > TOLERANCIA_CANTIDAD if en_eeuu else simbolo in historia["posiciones"]
        cobros = [
            dia_local(item.momento)
            for item in historia["movimientos"]
            if item.simbolo == simbolo and item.en_eeuu == en_eeuu and item.es_amortizacion
        ]
        dias = [dia for dia, _ in operaciones]
        pedidos.append(
            {
                "simbolo": simbolo,
                "mercado": mercados.get(simbolo, "") if en_eeuu else "bcba",
                "tipo": "ACCION" if en_eeuu else tipos.get(simbolo, ""),
                "desde": min(dias),
                "hasta": hasta if sigue else max([*dias, *cobros]),
            }
        )
    return pedidos


def _get_cortes(primero: date, hasta: date) -> List[date]:
    """Ultimo dia de cada mes; el primero es anterior a toda operacion y el ultimo es `hasta`."""
    cortes = [primero.replace(day=1) - timedelta(days=1)]
    while True:
        fin = (pd.Timestamp(cortes[-1]) + pd.offsets.MonthEnd(1)).date()
        if fin >= hasta:
            return [*cortes, hasta]
        cortes.append(fin)


def _valuar_activos(historia: Dict, cortes: List[date], hasta: date) -> tuple[Dict, np.ndarray]:
    """Valor de cada activo en cada corte y que se puso en el, y cuanto de ese valor total es estimado."""
    dolar = historia["unidades"]["dolares"]
    movimientos = [item for item in historia["movimientos"] if item.monto is not None]
    separar_compras_de_dolares(movimientos)
    # (fecha, cantidad, monto puesto, clase, es amortizacion): lo que sale va en negativo.
    cambios, gastos = defaultdict(list), defaultdict(list)
    for item in movimientos:
        # Aparte: el precio por titulo sale del monto sin gastos.
        if item.gasto:
            gastos[(item.simbolo, item.en_eeuu)].append((dia_local(item.momento), item.gasto))
        signo = 1 if item.clase == "compra" else -1
        cambios[(item.simbolo, item.en_eeuu)].append(
            (dia_local(item.momento), item.cambio, signo * item.monto, item.clase, item.es_amortizacion)
        )
    for flujo in historia["flujos"]:
        if flujo["simbolo"]:
            entra = flujo["tipo"] == FlujoExterno.Tipo.TITULOS_RECIBIDOS
            cantidad = flujo["cantidad"] if entra else -flujo["cantidad"]
            cambios[(flujo["simbolo"], False)].append(
                (flujo["fecha"], cantidad, flujo["monto"] or 0.0, "transferencia", False)
            )
    for simbolo in historia["posiciones"]:
        cambios[(simbolo, False)]  # Algo que se tiene sin ninguna operacion tambien cuenta.

    simbolos = {simbolo for simbolo, _ in cambios}
    precios = _get_precios(simbolos)
    fotos, en_dolares = _get_fotos(simbolos, hasta, dolar)
    activos, estimados = {}, np.zeros(len(cortes))
    for (simbolo, en_eeuu), filas in cambios.items():
        filas = sorted(filas, key=lambda fila: fila[0])
        final = {} if en_eeuu else historia["posiciones"].get(simbolo, {})
        valores, estimado = _valuar(
            filas,
            final.get("cantidad", 0.0) if not en_eeuu else max(0.0, sum(fila[1] for fila in filas)),
            None if en_eeuu else final.get("valor", 0.0),
            [] if en_eeuu else fotos.get(simbolo, []),
            precios.get((simbolo, en_eeuu), {}),
            cortes,
            dolar if en_eeuu or simbolo in en_dolares else None,
        )
        estimados += estimado
        puesto = [(fila[0], fila[2]) for fila in filas] + gastos[(simbolo, en_eeuu)]
        # La cuenta de EE.UU. va en una sola linea, como en el resto de la pagina.
        clave = EEUU if en_eeuu else simbolo
        if clave in activos:
            activos[clave]["valores"] = activos[clave]["valores"] + valores
            activos[clave]["puesto"] += puesto
        else:
            activos[clave] = {"valores": valores, "puesto": puesto}
    if EEUU in activos:
        activos[EEUU]["valores"][-1] = float(get_titulos_eeuu_ars(hasta))
    return activos, estimados


def _valuar(
    filas: List[tuple], cantidad_final: float, valor_final: float | None, fotos: List[tuple],
    fuentes: Dict[str, pd.Series], cortes: List[date], dolar: pd.Series | None,
) -> tuple[np.ndarray, np.ndarray]:  # fmt: skip
    """Valor en pesos en cada corte, y cuanto de el se estimo. Todo en titulos de hoy, despues de los splits."""
    operadas = _aplicar_splits_informados([fila for fila in filas if abs(fila[1]) > TOLERANCIA_CANTIDAD / 100])
    fechas = [fila[0] for fila in operadas]
    cantidades = _ajustar_splits([fila[1] for fila in operadas], [abs(fila[2]) for fila in operadas], cantidad_final)
    conocidos = {
        dia: abs(monto / cantidad) for (dia, _, monto, _, _), cantidad in zip(operadas, cantidades) if monto
    }

    resto = sum(cantidades)
    amortizaciones = [fila[0] for fila in filas if fila[4]]
    if not cantidad_final and resto > TOLERANCIA_CANTIDAD and amortizaciones:
        # Vencio: ese dia dejo de estar y valia lo que pago.
        vencimiento = amortizaciones[-1]
        conocidos[vencimiento] = -sum(f[2] for f in filas if f[0] == vencimiento and f[3] == "cobro") / resto
        fechas.append(vencimiento)
        cantidades.append(-resto)
    elif cantidad_final and resto > 0:
        # Unos pocos titulos sin explicar se reparten en toda la historia.
        cantidades = [cantidad * cantidad_final / resto for cantidad in cantidades]

    def tenencia(dia: date) -> float:
        return max(0.0, sum(cantidad for fecha, cantidad in zip(fechas, cantidades) if fecha <= dia))

    for dia, cantidad, valor in fotos:
        tenia = tenencia(dia)
        if tenia and (abs(tenia / cantidad - 1) < 0.02 or es_razon_de_split(tenia / cantidad)):
            conocidos[dia] = valor / tenia
    if valor_final and cantidad_final:
        conocidos[cortes[-1]] = valor_final / cantidad_final
    if dolar is not None:
        conocidos = {
            dia: precio / nivel for dia, precio in conocidos.items() if (nivel := nivel_del_dia(dolar, dia))
        }
    precios = _combinar(_to_serie(conocidos), fuentes, fechas[0] if fechas else cortes[-1])

    valores, estimados = np.zeros(len(cortes)), np.zeros(len(cortes))
    for i, corte in enumerate(cortes):
        cantidad = tenencia(corte)
        if i == len(cortes) - 1 and valor_final is not None:
            valores[i] = valor_final
            continue
        if cantidad <= TOLERANCIA_CANTIDAD / 100 or precios.empty:
            continue
        precio = nivel_del_dia(precios, corte)
        estimar = precio is None
        if estimar:
            precio = _interpolar(precios, corte)
        valores[i] = cantidad * precio * (nivel_del_dia(dolar, corte) or 0 if dolar is not None else 1)
        estimados[i] = valores[i] if estimar else 0.0
    return valores, estimados


def _aplicar_splits_informados(operadas: List[tuple]) -> List[tuple]:
    """Un split llega como titulos recibidos: pasa lo anterior a titulos de despues y saca esa fila.

    Los que no multiplican la tenencia son un dividendo en titulos y quedan como una entrada sin costo.
    """
    resultado = []
    for fila in operadas:
        antes = sum(anterior[1] for anterior in resultado)
        if fila[3] == "cobro" and antes > 0 and es_razon_de_split((antes + fila[1]) / antes):
            razon = (antes + fila[1]) / antes
            resultado = [(dia, cantidad * razon, *resto) for dia, cantidad, *resto in resultado]
        else:
            resultado.append(fila)
    return resultado


def _ajustar_splits(cantidades: List[float], montos: List[float], final: float) -> List[float]:
    """Pasa lo operado antes de un split a titulos de despues. Entre varias fechas posibles gana la del precio."""
    if abs(sum(cantidades) - final) <= TOLERANCIA_CANTIDAD:
        return cantidades
    splits = buscar_splits(0.0, cantidades, final)
    if not splits:
        return cantidades

    def salto(split: tuple) -> float:
        """Cuanto cambia el precio por titulo alrededor del split, ya corregido: lo mas cerca de cero."""
        corte, razon = split
        if not 0 < corte < len(cantidades) or not montos[corte - 1] or not montos[corte]:
            return 1.0
        antes = montos[corte - 1] / abs(cantidades[corte - 1]) / razon
        return abs(np.log(montos[corte] / abs(cantidades[corte]) / antes))

    corte, razon = min(splits, key=salto)
    return [cantidad * razon if i < corte else cantidad for i, cantidad in enumerate(cantidades)]


def _combinar(conocidos: pd.Series, fuentes: Dict[str, pd.Series], desde: date) -> pd.Series:
    """Precios de mercado, de la fuente que cubra mas meses, mas los de las operaciones y las posiciones guardadas."""
    mejor = pd.Series(dtype=float)
    meses_mejor = 0
    for serie in fuentes.values():
        serie = _llevar_a_precio_por_titulo(serie, conocidos)
        if serie.empty:
            continue
        meses = serie[serie.index >= pd.Timestamp(desde)].index.to_period("M").nunique()
        if meses > meses_mejor:
            mejor, meses_mejor = serie, meses
    if mejor.empty:
        return conocidos
    return pd.concat([mejor, conocidos[~conocidos.index.isin(mejor.index)]]).sort_index()


def _llevar_a_precio_por_titulo(serie: pd.Series, conocidos: pd.Series) -> pd.Series:
    """Los bonos cotizan cada 100 y una fuente puede no corregir los splits: se compara con lo que se pago.

    Si aun asi no se parecen, es otro instrumento y no se usa.
    """
    razon = _comparar(serie, conocidos)
    if razon is not None and 1 / FACTOR_MAXIMO < razon * 100 < FACTOR_MAXIMO:
        return serie / 100
    serie = _corregir_splits(serie)
    razon = _comparar(serie, conocidos)
    return serie if razon is not None and 1 / FACTOR_MAXIMO < razon < FACTOR_MAXIMO else pd.Series(dtype=float)


def _comparar(serie: pd.Series, conocidos: pd.Series) -> float | None:
    razones = [
        precio / cercano for dia, precio in conocidos.items() if (cercano := nivel_del_dia(serie, dia.date())) and precio
    ]
    return float(np.median(razones)) if razones else None


def _corregir_splits(serie: pd.Series) -> pd.Series:
    """Lleva los precios anteriores a cada salto de ratio a titulos de hoy."""
    factor = serie.shift(1) / serie
    dias = serie.index.to_series().diff().dt.days
    saltos = factor[(dias <= MAX_DIAS_ENTRE_PRECIOS) & ~factor.between(1 / FACTOR_MAXIMO, FACTOR_MAXIMO)]
    serie = serie.copy()
    for dia, salto in saltos.items():
        razon = round(max(salto, 1 / salto) * 2) / 2
        serie[serie.index < dia] *= razon if salto < 1 else 1 / razon
    return serie


def _interpolar(precios: pd.Series, dia: date) -> float:
    # En dias: la precision interna de las fechas cambia segun de donde salio cada serie.
    dias = (precios.index - pd.Timestamp("2000-01-01")).days
    return float(np.exp(np.interp((pd.Timestamp(dia) - pd.Timestamp("2000-01-01")).days, dias, np.log(precios))))


def _medir_meses(activo: Dict, cortes: List[date], hasta: date, unidades: Dict) -> List[Dict]:
    """Ganancia de un activo en cada mes y unidad. La real queda en pesos de hoy."""
    valores = activo["valores"]
    meses = [{} for _ in cortes[1:]]
    for unidad, serie in (("ganancia", None), *((f"ganancia_{nombre}", serie) for nombre, serie in unidades.items())):
        actual = nivel_del_dia(serie, hasta) if unidad == "ganancia_real" else 1.0
        en_unidad = [_pasar(valor, serie, corte) for valor, corte in zip(valores, cortes)]
        puestos = [0.0] * len(meses)
        for dia, monto in activo["puesto"]:
            mes = np.searchsorted(cortes, dia) - 1
            convertido = _pasar(monto, serie, dia)
            puestos[mes] = None if convertido is None or puestos[mes] is None else puestos[mes] + convertido
        for i, mes in enumerate(meses):
            partes = (en_unidad[i + 1], en_unidad[i], puestos[i], actual)
            mes[unidad] = None if None in partes else (partes[0] - partes[1] - partes[2]) * actual
    return meses


def _medir_cauciones(cauciones: List[Dict], hasta: date, unidades: Dict) -> Dict:
    """El interes, menos lo que el dolar o la inflacion le quitaron a la plata colocada."""
    resultado = {"ganancia": sum(item["devuelto"] - item["colocado"] for item in cauciones)}
    for nombre, serie in unidades.items():
        actual = nivel_del_dia(serie, hasta) if nombre == "real" else 1.0
        partes = [
            (_pasar(item["devuelto"], serie, item["liquidada"]), _pasar(item["colocado"], serie, item["colocada"]))
            for item in cauciones
        ]
        falta = actual is None or any(None in parte for parte in partes)
        resultado[f"ganancia_{nombre}"] = None if falta else sum(a - b for a, b in partes) * actual
    return resultado


def _es_estimado(estimado: float, total: float) -> bool:
    return bool(total and estimado / total > MAXIMO_ESTIMADO)


def _pasar(monto: float, serie: pd.Series | None, dia: date) -> float | None:
    if serie is None or not monto:
        return float(monto)
    nivel = nivel_del_dia(serie, dia)
    return float(monto) / nivel if nivel else None


def _sumar(filas: List[Dict], unidad: str) -> float | None:
    valores = [fila[unidad] for fila in filas]
    return None if None in valores else sum(valores)


def _get_precios(simbolos: set) -> Dict[tuple, Dict[str, pd.Series]]:
    """Cierres por activo, cuenta y fuente. Dos fuentes no se mezclan: ajustan distinto los splits."""
    filas = pd.DataFrame(
        IOLHistoricalPriceSnapshot.objects.filter(simbolo__in=simbolos, close__gt=0)
        .order_by("fecha")
        .annotate(cierre=Cast("close", FloatField()))
        .values_list("simbolo", "mercado", "source", "fecha", "cierre"),
        columns=["simbolo", "mercado", "source", "fecha", "cierre"],
    )
    precios: Dict[tuple, Dict[str, pd.Series]] = defaultdict(dict)
    if filas.empty:
        return precios
    filas["fecha"] = pd.to_datetime(filas["fecha"])
    filas["eeuu"] = filas["mercado"].str.upper() != "BCBA"
    for (simbolo, en_eeuu, fuente), grupo in filas.groupby(["simbolo", "eeuu", "source"]):
        precios[(simbolo, bool(en_eeuu))][fuente] = grupo.drop_duplicates("fecha", keep="last").set_index("fecha")["cierre"]
    return precios


def _get_fotos(simbolos: set, hasta: date, dolar: pd.Series) -> tuple[Dict[str, List[tuple]], set]:
    """`(dia, cantidad, valor en pesos)` de la ultima sincronizacion de cada dia, y los activos en dolares."""
    filas = (
        ActivoPortafolioSnapshot.objects.filter(simbolo__in=simbolos, cantidad__gt=0, valorizado__gt=0)
        .order_by("fecha_extraccion")
        .values_list("simbolo", "fecha_extraccion", "cantidad", "valorizado", "moneda")
    )
    fotos, en_dolares = defaultdict(dict), set()
    for simbolo, momento, cantidad, valor, moneda in filas:
        if normalize_currency(moneda) == "USD":
            en_dolares.add(simbolo)
        if dia_local(momento) < hasta:
            fotos[simbolo][dia_local(momento)] = (float(cantidad), float(valor))
    resultado = {}
    for simbolo, dias in fotos.items():
        resultado[simbolo] = [
            (dia, cantidad, valor * nivel)
            for dia, (cantidad, valor) in dias.items()
            if (nivel := nivel_del_dia(dolar, dia) if simbolo in en_dolares else 1.0)
        ]
    return resultado, en_dolares


def _to_serie(valores: Dict[date, float]) -> pd.Series:
    valores = {dia: valor for dia, valor in valores.items() if valor > 0}
    return pd.Series(list(valores.values()), index=pd.to_datetime(list(valores)), dtype=float).sort_index()

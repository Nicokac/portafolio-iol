"""Cuanto gano cada activo: lo que vale, menos lo que valia, lo que se puso y los gastos, mas lo que se cobro.

Todo en pesos. Lo operado o cobrado en dolares se pasa al dolar del dia en que ocurrio.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, List

import pandas as pd
from django.db.models.functions import Coalesce

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    get_usd_ars_rate,
    has_usd_positions,
    normalize_currency,
)
from apps.core.services.dolar_history import MARGEN_DIAS, get_dolar
from apps.core.services.flujos_externos import get_cobertura, get_flujos
from apps.core.services.patrimonio_history import dia_local, get_titulos_eeuu_ars, keep_latest_extraction
from apps.operaciones_iol.models import FlujoExterno, OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot

MERCADOS_EEUU = {"NYSE", "NASDAQ", "AMEX", "NYSEARCA", "ARCA"}
_SUFIJO_COBRO_DOLAR = " US$"
# AL30D y AL30C son el bono AL30 operado en dolares (MEP y cable).
_BONO_EN_DOLARES = re.compile(r"^(?P<base>[A-Z0-9]*\d)[CD]$")
TOLERANCIA_CANTIDAD = 0.01
# Parte de lo que se tiene hoy que puede quedar sin explicar para medir desde el principio.
MAXIMO_SIN_EXPLICAR = 0.05


@dataclass
class Movimiento:
    momento: datetime
    simbolo: str
    clase: str  # compra, venta o cobro
    monto: float | None  # En pesos; None si no hay dolar cercano.
    cantidad: float  # En un cobro, los titulos recibidos: por un split o como dividendo.
    en_dolares: bool
    en_eeuu: bool
    es_amortizacion: bool
    gasto: float = 0.0  # Comision, IVA y derechos, en pesos. No estan en el monto.
    sin_gasto: bool = False  # Compra o venta de la que todavia no se saben los gastos.

    @property
    def cambio(self) -> float:
        """Titulos que entran (+) o salen (-)."""
        return -self.cantidad if self.clase == "venta" else self.cantidad


def get_ganancias(desde: date, hasta: date) -> Dict | None:
    """Ganancia por activo entre dos dias con posiciones guardadas. None si falta alguna de las dos."""
    inicio, fin = _get_foto(desde), _get_foto(hasta)
    if not inicio or not fin or desde >= hasta:
        return None

    movimientos = _leer_operaciones(_operaciones().filter(fecha__gt=inicio["momento"], fecha__lte=fin["momento"]))
    return _medir(inicio["posiciones"], fin["posiciones"], movimientos, desde, hasta)


def leer_historia(hasta: date) -> Dict | None:
    """Todo lo operado y transferido desde la primera operacion. None si falta importar el principio."""
    cobertura, fin = get_cobertura(), _get_foto(hasta)
    if not cobertura or not fin:
        return None
    movimientos = _leer_operaciones(_operaciones().filter(fecha__lte=fin["momento"]))
    antes_de_todo = cobertura[0] - timedelta(days=1)
    if not movimientos or dia_local(movimientos[0].momento) < cobertura[0]:
        return None
    flujos = get_flujos(antes_de_todo, hasta)
    primero = min([dia_local(movimientos[0].momento), *(flujo["fecha"] for flujo in flujos)])
    return {
        "antes_de_todo": antes_de_todo,
        "primero": primero,
        "posiciones": fin["posiciones"],
        "movimientos": movimientos,
        "flujos": flujos,
        "unidades": {"dolares": get_dolar(primero, hasta)["serie"], "real": _get_uva(primero, hasta)},
    }


def get_ganancias_desde_inicio(hasta: date) -> Dict | None:
    """Ganancia de cada activo desde la primera operacion, en pesos, en dolares y descontada la inflacion.

    Como se empezo de cero no hacen falta posiciones viejas. None si los movimientos importados no
    llegan hasta el principio: se nota porque no explican lo que se tiene hoy.
    """
    historia = leer_historia(hasta)
    if not historia:
        return None
    flujos, unidades = historia["flujos"], historia["unidades"]
    resultado = _medir(
        {}, historia["posiciones"], historia["movimientos"], historia["antes_de_todo"], hasta, unidades
    )
    tenencia = sum(fila["final"] for fila in resultado["activos"])
    if sum(fila["sin_explicar"] for fila in resultado["activos"]) > tenencia * MAXIMO_SIN_EXPLICAR:
        return None
    return {
        **resultado,
        "desde": historia["primero"],
        # Lo mismo para todo el patrimonio: lo que se tiene menos lo que se puso.
        "medir_total": lambda final: _medir_unidades(
            [(flujo["fecha"], flujo["monto"] or 0) for flujo in flujos], final, hasta, unidades
        ),
    }


def _medir(
    iniciales: Dict, finales: Dict, movimientos: List[Movimiento], desde: date, hasta: date, unidades: Dict | None = None
) -> Dict:
    sin_valuar = {item.simbolo for item in movimientos if item.monto is None}
    movimientos = [item for item in movimientos if item.monto is not None]
    compras_de_dolares = separar_compras_de_dolares(movimientos)
    transferencias = [flujo for flujo in get_flujos(desde, hasta) if flujo["simbolo"]]
    sin_valuar |= {flujo["simbolo"] for flujo in transferencias if flujo["monto"] is None}

    por_simbolo = defaultdict(list)
    for item in movimientos:
        if not item.en_eeuu:
            por_simbolo[item.simbolo].append(item)
    transferidos = defaultdict(list)
    for flujo in transferencias:
        transferidos[flujo["simbolo"]].append(flujo)

    activos = []
    for simbolo in {*iniciales, *finales, *por_simbolo, *transferidos}:
        fila = _armar_fila(
            simbolo,
            iniciales.get(simbolo, {}),
            finales.get(simbolo, {}),
            por_simbolo[simbolo],
            transferidos[simbolo],
            hasta,
            unidades,
        )
        if any(fila[campo] for campo in ("inicial", "compras", "ventas", "cobros", "final")):
            activos.append(fila)

    eeuu = _armar_fila(
        "EE.UU.",
        {"valor": 0.0 if unidades else float(get_titulos_eeuu_ars(desde))},
        {"valor": float(get_titulos_eeuu_ars(hasta))},
        [item for item in movimientos if item.en_eeuu],
        [],
        hasta,
        unidades,
    )
    return {
        "desde": desde,
        "hasta": hasta,
        "activos": sorted(activos, key=lambda fila: -fila["ganancia"]),
        "eeuu": eeuu if any(eeuu[campo] for campo in ("inicial", "compras", "final")) else None,
        "compras_de_dolares": compras_de_dolares,
        "sin_valuar": sorted(sin_valuar),
        "sin_explicar": sorted(fila["simbolo"] for fila in activos if fila["sin_explicar"]),
        "sin_gastos": sum(item.sin_gasto for item in movimientos),
    }


def get_cobros(desde: date, hasta: date) -> Dict[str, float]:
    """Dividendos, rentas y amortizaciones por activo, en pesos. No incluye la cuenta de EE.UU."""
    cobros = defaultdict(float)
    for item in _leer_operaciones(
        _operaciones().filter(tipo__istartswith="pago", fecha__date__gte=desde, fecha__date__lte=hasta)
    ):
        if item.monto and not item.en_eeuu:
            cobros[item.simbolo] += item.monto
    return dict(cobros)


def medir_ganancia_en_pesos(portafolio: list) -> list:
    """Corrige la ganancia de las posiciones en dolares, ya expresadas en pesos.

    IOL informa cuantos dolares se ganaron. En pesos tambien cuenta lo que subio el dolar desde cada
    compra. Solo se corrige si las operaciones guardadas explican toda la cantidad.
    """
    en_dolares = [activo for activo in portafolio if normalize_currency(getattr(activo, "moneda", None)) == "USD"]
    if not en_dolares:
        return portafolio
    por_simbolo = defaultdict(list)
    simbolos = [activo.simbolo for activo in en_dolares]
    for item in _leer_operaciones(_operaciones().filter(simbolo__in=simbolos).exclude(tipo__istartswith="pago")):
        por_simbolo[item.simbolo].append(item)
    for activo in en_dolares:
        costo = _costo_en_pesos(por_simbolo[activo.simbolo], float(activo.cantidad or 0))
        if not costo:
            continue
        activo.ganancia_porcentaje_usd = float(activo.ganancia_porcentaje or 0)
        activo.ganancia_dinero = activo.valorizado - type(activo.valorizado)(str(costo))
        activo.ganancia_porcentaje = activo.ganancia_dinero / type(activo.valorizado)(str(costo)) * 100
    return portafolio


def _costo_en_pesos(movimientos: List[Movimiento], cantidad_actual: float) -> float | None:
    """Costo promedio de lo que queda: cada venta se lleva su parte."""
    cantidad = costo = 0.0
    for item in movimientos:
        if item.monto is None or not item.cantidad:
            return None
        if item.clase == "compra":
            cantidad += item.cantidad
            costo += item.monto
        else:
            if item.cantidad > cantidad + TOLERANCIA_CANTIDAD:
                return None
            costo *= max(0.0, 1 - item.cantidad / cantidad)
            cantidad -= item.cantidad
    return costo if costo > 0 and abs(cantidad - cantidad_actual) <= TOLERANCIA_CANTIDAD else None


def _medir_unidades(puesto: List[tuple], final: float, hasta: date, unidades: Dict) -> Dict:
    """Ganancia en pesos y en cada unidad. `puesto` es lo invertido en cada fecha; negativo, lo que volvio.

    La ganancia real queda en pesos de hoy. Una unidad sin dato en alguna fecha da None.
    """
    ganancia = {"ganancia": final - sum(monto for _, monto in puesto)}
    for nombre, serie in unidades.items():
        actual = nivel_del_dia(serie, hasta)
        niveles = [(monto, nivel_del_dia(serie, fecha)) for fecha, monto in puesto if monto]
        if not actual or any(not nivel for _, nivel in niveles):
            ganancia[f"ganancia_{nombre}"] = None
            continue
        valor = final / actual - sum(monto / nivel for monto, nivel in niveles)
        ganancia[f"ganancia_{nombre}"] = valor * actual if nombre == "real" else valor
    return ganancia


def _get_uva(desde: date, hasta: date) -> pd.Series:
    filas = MacroSeriesSnapshot.objects.filter(
        series_key="uva", value__gt=0, fecha__gte=desde - timedelta(days=MARGEN_DIAS), fecha__lte=hasta
    ).order_by("fecha")
    valores = dict(filas.values_list("fecha", "value"))
    return pd.Series([float(valor) for valor in valores.values()], index=pd.to_datetime(list(valores)), dtype=float)


def _armar_fila(
    simbolo: str,
    inicio: Dict,
    fin: Dict,
    movimientos: List[Movimiento],
    transferencias: List[Dict],
    hasta: date,
    unidades: Dict | None = None,
) -> Dict:
    montos = {"compra": 0.0, "venta": 0.0, "cobro": 0.0}
    for item in movimientos:
        montos[item.clase] += item.monto
    for flujo in transferencias:
        montos["compra" if flujo["tipo"] == FlujoExterno.Tipo.TITULOS_RECIBIDOS else "venta"] += abs(flujo["monto"] or 0)
    inicial, final = inicio.get("valor", 0.0), fin.get("valor", 0.0)
    invertido = inicial + montos["compra"]
    gastos = sum(item.gasto for item in movimientos)
    ganancia = final - invertido + montos["venta"] + montos["cobro"] - gastos
    extra = {}
    if unidades:
        puesto = [(dia_local(i.momento), i.monto if i.clase == "compra" else -i.monto) for i in movimientos]
        puesto += [(dia_local(item.momento), item.gasto) for item in movimientos]
        puesto += [(flujo["fecha"], flujo["monto"] or 0) for flujo in transferencias]
        extra = _medir_unidades(puesto, final, hasta, unidades)
    vencio = any(item.es_amortizacion for item in movimientos) and not montos["venta"]
    return {
        "simbolo": simbolo,
        "nombre": fin.get("nombre") or inicio.get("nombre") or "",
        "inicial": inicial,
        "compras": montos["compra"],
        "ventas": montos["venta"],
        "cobros": montos["cobro"],
        "gastos": gastos,
        "final": final,
        "ganancia": ganancia,
        "pct": ganancia / invertido * 100 if invertido > 0 else None,
        "estado": "" if final else "Vencido" if vencio else "Vendido",
        "sin_explicar": _valor_sin_explicar(
            inicio.get("cantidad", 0.0), fin.get("cantidad", 0.0), movimientos, transferencias, vencio,
            final or montos["venta"] + montos["cobro"], invertido,
        ),
        **extra,
    }  # fmt: skip


def _valor_sin_explicar(
    inicial: float,
    final: float,
    movimientos: List[Movimiento],
    transferencias: List[Dict],
    vencio: bool,
    valor: float,
    invertido: float,
) -> float:
    """Valor de los titulos que las operaciones no explican: falta importar algo. Un split no es una operacion."""
    if not final and vencio:
        # Vencio algo que nunca se compro.
        return 0.0 if invertido else valor
    transferidos = [
        (flujo["fecha"], flujo["cantidad"] if flujo["tipo"] == FlujoExterno.Tipo.TITULOS_RECIBIDOS else -flujo["cantidad"])
        for flujo in transferencias
    ]
    faltantes = []
    # Un split puede verse en la cartera antes de que IOL lo anote: se prueba tambien sin los titulos recibidos.
    for con_recibidos in (True, False):
        operados = [
            (item.momento.date(), item.cambio) for item in movimientos if con_recibidos or item.clase != "cobro"
        ]
        cambios = [cambio for _, cambio in sorted([*operados, *transferidos], key=lambda item: item[0])]
        esperada = inicial + sum(cambios)
        if abs(esperada - final) <= TOLERANCIA_CANTIDAD or buscar_splits(inicial, cambios, final):
            return 0.0
        faltantes.append(abs(esperada - final) / max(final, abs(esperada)))
    return valor * min(1.0, *faltantes)


def buscar_splits(inicial: float, cambios: List[float], final: float) -> List[tuple]:
    """Splits que explican la cantidad final: `(operaciones anteriores, titulos nuevos por cada viejo)`.

    Pudo ser antes o despues de cada operacion: 3 a 1, o 1 a 10 si es inverso.
    """
    splits = []
    for corte in range(len(cambios) + 1):
        antes, despues = inicial + sum(cambios[:corte]), final - sum(cambios[corte:])
        if antes > 0 and despues > 0 and es_razon_de_split(despues / antes):
            splits.append((corte, despues / antes))
    return splits


def es_razon_de_split(razon: float) -> bool:
    razon = max(razon, 1 / razon)
    return razon >= 1.5 and abs(razon * 2 - round(razon * 2)) < 0.01


def separar_compras_de_dolares(movimientos: List[Movimiento]) -> List[str]:
    """Comprar un bono en pesos y venderlo el mismo dia en dolares es comprar dolares, no invertir en el bono.

    Descuenta esa parte de los movimientos (tambien al reves), con sus gastos, y devuelve los bonos usados.
    """
    grupos = defaultdict(list)
    for item in movimientos:
        if item.clase != "cobro" and not item.en_eeuu and item.cantidad:
            grupos[(item.simbolo, dia_local(item.momento))].append(item)
    usados = set()
    for (simbolo, _), grupo in grupos.items():
        for compra_en_dolares in (False, True):
            compras = [i for i in grupo if i.clase == "compra" and i.en_dolares is compra_en_dolares]
            ventas = [i for i in grupo if i.clase == "venta" and i.en_dolares is not compra_en_dolares]
            comprado, vendido = sum(i.cantidad for i in compras), sum(i.cantidad for i in ventas)
            cantidad = min(comprado, vendido)
            if not cantidad:
                continue
            usados.add(simbolo)
            for lado, total in ((compras, comprado), (ventas, vendido)):
                for item in lado:
                    item.monto *= 1 - cantidad / total
                    item.cantidad *= 1 - cantidad / total
                    item.gasto *= 1 - cantidad / total
    return sorted(usados)


def _get_foto(dia: date) -> Dict | None:
    """Ultimas posiciones del dia, en pesos. La caucion no cuenta: es liquidez, no un activo que suba o baje."""
    posiciones = keep_latest_extraction(list(ActivoPortafolioSnapshot.objects.filter(fecha_extraccion__date=dia)))
    if not posiciones:
        return None
    momento = posiciones[0].fecha_extraccion
    if has_usd_positions(posiciones):
        cuentas = keep_latest_extraction(list(ResumenCuentaSnapshot.objects.filter(fecha_extraccion__date=dia)))
        cotizacion = get_usd_ars_rate(cuentas, as_of=dia)
        if not cotizacion:
            return None
        convert_usd_positions_to_ars(posiciones, cotizacion)
    agrupadas = {}
    for activo in posiciones:
        if activo.tipo == "CAUCIONESPESOS":
            continue
        fila = agrupadas.setdefault(activo.simbolo, {"nombre": activo.descripcion, "cantidad": 0.0, "valor": 0.0})
        fila["cantidad"] += float(activo.cantidad or 0)
        fila["valor"] += float(activo.valorizado or 0)
    return {"momento": momento, "posiciones": agrupadas}


def _operaciones():
    """`fecha` es la de ejecucion o, si IOL no la informo, la de la orden."""
    return OperacionIOL.objects.annotate(fecha=Coalesce("fecha_operada", "fecha_orden"))


def _leer_operaciones(consulta) -> List[Movimiento]:
    """Operaciones terminadas con el simbolo de la posicion y el monto en pesos, de la mas vieja a la mas nueva."""
    operaciones = [
        operacion
        for operacion in consulta.filter(estado__iexact="terminada").order_by("fecha")
        if _clase(operacion.tipo)
        and (operacion.monto_operado is not None or _tiene_gastos(operacion) or _titulos_recibidos(operacion))
    ]
    if not operaciones:
        return []
    fondos_en_dolares = {
        simbolo
        for simbolo, moneda in ActivoPortafolioSnapshot.objects.order_by().values_list("simbolo", "moneda").distinct()
        if normalize_currency(moneda) == "USD"
    }
    dolar = get_dolar(dia_local(operaciones[0].fecha), dia_local(operaciones[-1].fecha))["serie"]
    movimientos = []
    for operacion in operaciones:
        en_dolares = _es_en_dolares(operacion, fondos_en_dolares)
        # Sin monto es el gasto de un cobro que esta en otra operacion, o un cobro en titulos.
        solo_gasto = operacion.monto_operado is None
        monto = float(operacion.monto_operado or 0)
        clase = _clase(operacion.tipo)
        gasto, gasto_en_dolares = float(operacion.aranceles_ars or 0), float(operacion.aranceles_usd or 0)
        if en_dolares or gasto_en_dolares:
            cotizacion = nivel_del_dia(dolar, dia_local(operacion.fecha))
            gasto += gasto_en_dolares * (cotizacion or 0)
            if en_dolares:
                monto = monto * cotizacion if cotizacion else None
        movimientos.append(
            Movimiento(
                momento=operacion.fecha,
                simbolo=_simbolo_base(operacion.simbolo, en_dolares),
                clase=clase,
                monto=monto,
                cantidad=_titulos_recibidos(operacion) if clase == "cobro" else float(operacion.cantidad_operada or 0),
                en_dolares=en_dolares,
                en_eeuu=_es_de_eeuu(operacion),
                es_amortizacion="amortiza" in operacion.tipo.lower() and not solo_gasto,
                gasto=gasto,
                sin_gasto=_faltan_gastos(operacion),
            )
        )
    return movimientos


def _clase(tipo: str) -> str | None:
    texto = tipo.lower()
    for prefijo, clase in (
        ("compra", "compra"), ("suscrip", "compra"), ("venta", "venta"), ("rescate", "venta"), ("pago", "cobro")
    ):  # fmt: skip
        if texto.startswith(prefijo):
            return clase
    return None


def _titulos_recibidos(operacion: OperacionIOL) -> float:
    """Titulos que entraron con un pago. Si el pago trae plata, la cantidad es la tenencia que lo genero."""
    if operacion.monto_operado is not None or _clase(operacion.tipo) != "cobro":
        return 0.0
    return float(operacion.cantidad_operada or 0)


def _tiene_gastos(operacion: OperacionIOL) -> bool:
    return bool(operacion.aranceles_ars or operacion.aranceles_usd)


def _faltan_gastos(operacion: OperacionIOL) -> bool:
    """La sincronizacion no los trae: llegan con la planilla. Los fondos no cobran y los cobros llegan netos."""
    return (
        operacion.tipo.lower().startswith(("compra", "venta"))
        and operacion.aranceles_ars is None
        and operacion.aranceles_usd is None
    )


def _es_de_eeuu(operacion: OperacionIOL) -> bool:
    return operacion.mercado.upper() in MERCADOS_EEUU or "estados_unidos" in operacion.pais_consulta.lower()


def _es_en_dolares(operacion: OperacionIOL, fondos_en_dolares: set) -> bool:
    """La API de IOL no siempre informa la moneda: entonces se deduce del simbolo o del mercado."""
    moneda = normalize_currency(operacion.moneda)
    if moneda in {"ARS", "USD"}:
        return moneda == "USD"
    return (
        operacion.simbolo.endswith(_SUFIJO_COBRO_DOLAR)
        or _es_de_eeuu(operacion)
        or operacion.simbolo in fondos_en_dolares
        or bool(_BONO_EN_DOLARES.match(operacion.simbolo))
    )


def _simbolo_base(simbolo: str, en_dolares: bool) -> str:
    simbolo = simbolo.removesuffix(_SUFIJO_COBRO_DOLAR)
    bono = _BONO_EN_DOLARES.match(simbolo) if en_dolares else None
    return bono["base"] if bono else simbolo


def nivel_del_dia(serie: pd.Series, dia: date) -> float | None:
    cercanas = serie.loc[pd.Timestamp(dia - timedelta(days=MARGEN_DIAS)) : pd.Timestamp(dia)]
    return float(cercanas.iloc[-1]) if len(cercanas) else None

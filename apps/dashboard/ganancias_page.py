"""Que activos ganaron y perdieron en cada periodo de Evolucion y desde la primera operacion."""
from itertools import groupby
from typing import Callable, Dict, List

from django.utils.formats import date_format

CANTIDAD_DESTACADOS = 5
UNIDADES = ("ganancia", "ganancia_dolares", "ganancia_real")


def build_ganancias_periodos(evolucion: Dict, get_ganancias: Callable, get_intereses: Callable) -> List[Dict]:
    """Un bloque por periodo, del mas largo al mas corto. Sin movimientos importados no hay ganancia que medir."""
    if not evolucion.get("es_rendimiento"):
        return []
    periodos = {cambio["desde"]: cambio for cambio in [evolucion["total"], *evolucion["periodos"]]}
    bloques = []
    for desde in sorted(periodos):
        cambio = periodos[desde]
        ganancias = get_ganancias(desde, cambio["hasta"])
        if ganancias:
            bloques.append(_build_bloque(ganancias, cambio["monto"], get_intereses(desde, cambio["hasta"])))
    return bloques


def build_ganancias_desde_inicio(evolucion: Dict, get_ganancias: Callable, get_intereses: Callable) -> Dict | None:
    """Desde la primera operacion, en pesos, en dolares y descontada la inflacion."""
    if not evolucion.get("es_rendimiento"):
        return None
    hasta = evolucion["total"]["hasta"]
    ganancias = get_ganancias(hasta)
    if not ganancias:
        return None
    total = ganancias["medir_total"](evolucion["total"]["final"])
    activos = ganancias["activos"]
    # Con anios de inflacion, el orden en pesos favorece a lo mas viejo.
    orden = "ganancia_real" if all(fila["ganancia_real"] is not None for fila in activos) else "ganancia"
    activos = sorted(activos, key=lambda fila: -fila[orden])
    de_activos = {unidad: _sumar(activos, unidad) for unidad in UNIDADES}
    eeuu = ganancias["eeuu"]
    return {
        **{clave: valor for clave, valor in ganancias.items() if clave != "medir_total"},
        "activos": activos,
        "ordenado_por_real": orden == "ganancia_real",
        "ganaron": [fila for fila in activos if fila[orden] > 0][:CANTIDAD_DESTACADOS],
        "perdieron": [fila for fila in reversed(activos) if fila[orden] < 0][:CANTIDAD_DESTACADOS],
        "de_activos": de_activos,
        "otros": {
            unidad: total[unidad] - de_activos[unidad] - ((eeuu[unidad] or 0) if eeuu else 0)
            if total[unidad] is not None and de_activos[unidad] is not None
            else None
            for unidad in UNIDADES
        },
        "total": total,
        "intereses": get_intereses(ganancias["desde"], hasta),
    }


def build_ganancias_por_mes(meses: List[Dict] | None) -> Dict | None:
    """Los meses y los anios, para el grafico y las tablas. Cada uno con lo que mas sumo y resto."""
    if not meses:
        return None
    por_mes = []
    for mes in meses:
        nombre = date_format(mes["mes"], "F Y")
        por_mes.append(_build_periodo([mes], f"{mes['mes']:%Y-%m}", nombre, date_format(mes["mes"], "M y")))
    por_anio = [
        _build_periodo(list(grupo), str(anio), str(anio), str(anio))
        for anio, grupo in groupby(meses, key=lambda mes: mes["mes"].year)
    ]
    return {
        "anios": por_anio[::-1],
        "meses": por_mes[::-1],
        "hasta": meses[-1]["hasta"],
        "hay_estimados": any(mes["estimado"] for mes in por_mes),
        "grafico": {"meses": por_mes, "anios": por_anio},
    }


def _build_periodo(meses: List[Dict], clave: str, nombre: str, corto: str) -> Dict:
    por_activo: Dict[str, List[Dict]] = {}
    for mes in meses:
        for fila in mes["activos"]:
            por_activo.setdefault(fila["simbolo"], []).append(fila)
    cauciones = [mes["caucion"] for mes in meses]
    periodo = {
        "clave": clave,
        "nombre": nombre,
        "corto": corto,
        "anio": meses[0]["mes"].year,
        # Lo que se estimo en el medio se compensa entre un mes y el siguiente.
        "estimado": meses[0]["estimado_al_inicio"] or meses[-1]["estimado_al_final"],
        "detalle": {},
    }
    for unidad in UNIDADES:
        periodo[unidad] = _sumar(meses, unidad)
        # Un activo sin dolar o inflacion de ese dia no se puede ordenar.
        activos = [(simbolo, _sumar(filas, unidad)) for simbolo, filas in por_activo.items()]
        activos = sorted([item for item in activos if item[1]], key=lambda item: -item[1])
        periodo["detalle"][unidad] = {
            "ganaron": [item for item in activos if item[1] > 0][:CANTIDAD_DESTACADOS],
            "perdieron": [item for item in reversed(activos) if item[1] < 0][:CANTIDAD_DESTACADOS],
            "caucion": _sumar(cauciones, unidad),
        }
    return periodo


def _sumar(filas: List[Dict], unidad: str) -> float | None:
    valores = [fila[unidad] for fila in filas]
    return None if None in valores else sum(valores)


def _build_bloque(ganancias: Dict, total: float, intereses: float | None) -> Dict:
    activos = ganancias["activos"]
    de_activos = sum(fila["ganancia"] for fila in activos)
    de_eeuu = ganancias["eeuu"]["ganancia"] if ganancias["eeuu"] else None
    return {
        **ganancias,
        "ganaron": [fila for fila in activos if fila["ganancia"] > 0][:CANTIDAD_DESTACADOS],
        "perdieron": [fila for fila in reversed(activos) if fila["ganancia"] < 0][:CANTIDAD_DESTACADOS],
        "de_activos": de_activos,
        "de_eeuu": de_eeuu,
        "intereses": intereses,
        # Dolares en cuenta y comisiones: lo que falta para llegar al total.
        "otros": total - de_activos - (de_eeuu or 0) - (intereses or 0),
        "total": total,
    }

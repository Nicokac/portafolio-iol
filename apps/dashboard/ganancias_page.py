"""Que activos ganaron y perdieron en cada periodo de Evolucion y desde la primera operacion."""
from typing import Callable, Dict, List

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

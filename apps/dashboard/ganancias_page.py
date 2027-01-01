"""Que activos ganaron y perdieron en cada periodo de Evolucion."""
from typing import Callable, Dict, List

CANTIDAD_DESTACADOS = 5


def build_ganancias_periodos(evolucion: Dict, get_ganancias: Callable) -> List[Dict]:
    """Un bloque por periodo, del mas largo al mas corto. Sin movimientos importados no hay ganancia que medir."""
    if not evolucion.get("es_rendimiento"):
        return []
    periodos = {cambio["desde"]: cambio for cambio in [evolucion["total"], *evolucion["periodos"]]}
    bloques = []
    for desde in sorted(periodos):
        cambio = periodos[desde]
        ganancias = get_ganancias(desde, cambio["hasta"])
        if ganancias:
            bloques.append(_build_bloque(ganancias, cambio["monto"]))
    return bloques


def _build_bloque(ganancias: Dict, total: float) -> Dict:
    activos = ganancias["activos"]
    de_activos = sum(fila["ganancia"] for fila in activos)
    de_eeuu = ganancias["eeuu"]["ganancia"] if ganancias["eeuu"] else None
    return {
        **ganancias,
        "ganaron": [fila for fila in activos if fila["ganancia"] > 0][:CANTIDAD_DESTACADOS],
        "perdieron": [fila for fila in reversed(activos) if fila["ganancia"] < 0][:CANTIDAD_DESTACADOS],
        "de_activos": de_activos,
        "de_eeuu": de_eeuu,
        # Intereses de la caucion, dolares en cuenta y comisiones: lo que falta para llegar al total.
        "otros": total - de_activos - (de_eeuu or 0),
        "total": total,
    }

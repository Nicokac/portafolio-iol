"""Datos de Estado de los datos: hasta que dia llega cada uno y como actualizarlo."""
from datetime import date, datetime, timedelta
from typing import Dict, List

AL_DIA, ATRASADO, ESPERA, FALTA = "al_dia", "atrasado", "espera", "falta"
# Una consulta mas vieja que esto no alcanza para decir que la fuente no publico.
DIAS_CONSULTA_RECIENTE = 2


def build_fila(
    *,
    nombre: str,
    uso: str,
    accion: str,
    hasta: date | None,
    dias_maximos: int,
    hoy: date,
    consultado: datetime | None = None,
) -> Dict:
    """`consultado` es la ultima vez que se pidio a la fuente: si fue hace poco, el atraso es de ella."""
    if hasta is None:
        estado = FALTA
    elif (hoy - hasta).days <= dias_maximos:
        estado = AL_DIA
    elif consultado and hoy - consultado.date() <= timedelta(days=DIAS_CONSULTA_RECIENTE):
        estado = ESPERA
    else:
        estado = ATRASADO
    return {"nombre": nombre, "uso": uso, "accion": accion, "hasta": hasta, "estado": estado}


def build_estado_datos(
    *,
    filas: List[Dict],
    dias_guardados: int,
    variaciones: int,
    variaciones_requeridas: int,
    ultima_automatica: Dict | None,
    fotos_inconsistentes: List[date],
) -> Dict:
    return {
        "filas": filas,
        "pendientes": [fila["nombre"] for fila in filas if fila["estado"] in {ATRASADO, FALTA}],
        "dias_guardados": dias_guardados,
        "variaciones": variaciones,
        "variaciones_requeridas": variaciones_requeridas,
        "ultima_automatica": ultima_automatica,
        "fotos_inconsistentes": fotos_inconsistentes,
    }

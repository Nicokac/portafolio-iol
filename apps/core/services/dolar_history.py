"""Dolar para medir en dolares: el MEP, que es al que se puede comprar, y si no alcanza el oficial."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Dict

import pandas as pd

from apps.core.models import MacroSeriesSnapshot

# Un feriado largo no deja un hueco mayor.
MARGEN_DIAS = 7
_SERIES = (("usdars_mep", "MEP"), ("usdars_oficial", "oficial"))


def get_dolar(desde: date, hasta: date) -> Dict:
    """Devuelve `{nombre, serie}` de la primera serie que cubre todo el periodo; si ninguna, del oficial."""
    resultado = {}
    for clave, nombre in _SERIES:
        filas = MacroSeriesSnapshot.objects.filter(
            series_key=clave, value__gt=0, fecha__gte=desde - timedelta(days=MARGEN_DIAS), fecha__lte=hasta
        ).order_by("fecha")
        valores = dict(filas.values_list("fecha", "value"))
        serie = pd.Series(list(valores.values()), index=pd.to_datetime(list(valores)), dtype=float)
        resultado = {"nombre": nombre, "serie": serie}
        if _cubre(list(valores), desde, hasta):
            break
    return resultado


def _cubre(fechas: list, desde: date, hasta: date) -> bool:
    if not fechas or fechas[0] > desde:
        return False
    return all((despues - antes).days <= MARGEN_DIAS for antes, despues in zip(fechas, [*fechas[1:], hasta]))

"""Filas de Cartera detallada: todo el patrimonio en una sola tabla."""
from datetime import date
from typing import Dict, List

from apps.dashboard.strategy_summary import COUNTRY_LABELS

UNCLASSIFIED_LABEL = "Sin clasificar"


def build_cartera_rows(
    *, portafolio: Dict, kpis: Dict, cobros: Dict[str, float] | None = None, cobros_desde: date | None = None
) -> List[Dict]:
    """Posiciones, cash y cuenta de EE.UU., de mayor a menor y con el peso sobre todo el patrimonio.

    `cobros` son los dividendos, rentas y amortizaciones por activo; None si no hay movimientos importados.
    """
    total = float(kpis.get("total_patrimonio_modelado") or 0)
    rows = [
        _build_position_row(item)
        for group in ("liquidez", "fci_cash_management", "inversion")
        for item in portafolio.get(group, [])
    ]
    cash = float(kpis.get("cash_disponible_broker") or 0)
    if cash:
        rows.append(_build_balance_row("Cash", "Saldo en cuenta", "Liquidez", cash))
    cash_a_liquidar = float(kpis.get("cash_a_liquidar_sin_caucion") or 0)
    if cash_a_liquidar:
        rows.append(_build_balance_row("A liquidar", "Operaciones sin liquidar", "Liquidez", cash_a_liquidar))
    titulos_eeuu = float(kpis.get("titulos_eeuu") or 0)
    if titulos_eeuu:
        rows.append(_build_balance_row("EE.UU.", "Cuenta de EE.UU. (sin detalle)", "Cuenta EE.UU.", titulos_eeuu))

    for row in rows:
        if cobros is not None and row.get("cantidad") is not None:
            row["cobrado"] = cobros.get(row["simbolo"], 0)
            row["cobrado_desde"] = cobros_desde
        row["peso"] = row["valor"] / total * 100 if total > 0 else None
    return sorted(rows, key=lambda row: -row["valor"])


def _build_position_row(item: Dict) -> Dict:
    activo = item["activo"]
    es_caucion = activo.tipo == "CAUCIONESPESOS"
    cantidad = float(activo.cantidad or 0)
    disponible = float(activo.disponible_inmediato or 0)
    return {
        "simbolo": "Caución" if es_caucion else activo.simbolo,
        "nombre": activo.descripcion,
        "tipo": item["tipo_traducido"],
        "valor": float(activo.valorizado or 0),
        # En una caucion IOL informa la tasa en el campo de variacion: no es una suba ni una baja.
        "variacion": None if es_caucion else float(activo.variacion_diaria or 0),
        "tasa": abs(float(activo.variacion_diaria or 0)) if es_caucion else None,
        "ganancia": float(activo.ganancia_dinero or 0),
        "ganancia_pct": float(activo.ganancia_porcentaje or 0),
        # Solo en las posiciones en dolares cuya ganancia se pudo medir en pesos.
        "ganancia_pct_usd": getattr(activo, "ganancia_porcentaje_usd", None),
        "tiene_detalle": True,
        "cantidad": None if es_caucion else cantidad,
        "precio": None if es_caucion else float(activo.ultimo_precio or 0),
        "costo": None if es_caucion else float(activo.ppc or 0),
        "signo_moneda": "US$" if item["moneda_traducida"] == "USD" else "$",
        "disponible": disponible if not es_caucion and disponible != cantidad else None,
        "sector": _classification(item["sector"]),
        "pais": COUNTRY_LABELS.get(item["pais_exposicion"], _classification(item["pais_exposicion"])),
        "bloque": _classification(item["bloque_estrategico"]),
        "fci_profile": item.get("fci_profile"),
        "mep_profile": item.get("mep_profile"),
    }


def _classification(value: str | None) -> str:
    return UNCLASSIFIED_LABEL if not value or value == "N/A" else value


def _build_balance_row(simbolo: str, nombre: str, tipo: str, valor: float) -> Dict:
    return {
        "simbolo": simbolo,
        "nombre": nombre,
        "tipo": tipo,
        "valor": valor,
        "variacion": None,
        "tasa": None,
        "ganancia": None,
        "ganancia_pct": None,
        "tiene_detalle": False,
    }

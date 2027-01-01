"""Datos de Riesgo avanzado: reune los detalles de Analytics v2 y traduce sus codigos."""
from typing import Dict, List

from apps.dashboard.strategy_summary import COUNTRY_LABELS, get_fragility_level

BUCKET_LABELS = {
    "equity_beta": "Acciones, CEDEARs y ETF",
    "fixed_income_ar": "Renta fija argentina",
    "liquidity_ars": "Caución y fondos comunes",
}
# Origen de cada retorno, segun el prefijo del codigo de referencia.
REFERENCE_LABELS = {
    "static": "Supuesto fijo de la app",
    "macro": "Tasa BADLAR",
    "benchmark": "Historial del índice de referencia",
}
WORST_ASSETS_LIMIT = 5


def build_riesgo_page(
    *,
    escenarios: Dict,
    crisis: Dict,
    riesgo: Dict,
    estilos: Dict,
    retorno: Dict,
) -> Dict:
    worst = escenarios.get("worst_scenario") or {}
    # El servicio los entrega por peso; la pagina muestra primero los que mas riesgo suman.
    items = sorted(riesgo.get("items", []), key=lambda item: item.get("contribution_pct") or 0, reverse=True)
    return {
        "escenarios": [_build_impact_row(row) for row in escenarios.get("scenarios", [])],
        "peor_escenario": worst.get("label") if (worst.get("total_impact_pct") or 0) < 0 else None,
        "activos_mas_afectados": _worst_assets(worst.get("by_asset", [])),
        "crisis": [
            {
                "label": row.get("label"),
                "description": row.get("description"),
                "fragilidad": row.get("fragility_score"),
                "nivel": get_fragility_level(row.get("fragility_score")),
                "pct": row.get("total_loss_pct"),
                "monto": row.get("total_loss_money"),
            }
            for row in crisis.get("stresses", [])
        ],
        "activos": items,
        "activos_sin_historial": sum(1 for item in items if item.get("used_volatility_fallback")),
        "volatilidad": _build_volatilidad(riesgo),
        "por_sector": riesgo.get("by_sector", []),
        "por_pais": [
            {**row, "key": COUNTRY_LABELS.get(row.get("key"), row.get("key"))} for row in riesgo.get("by_country", [])
        ],
        "estilos": estilos.get("factors", []),
        "sin_estilo": [item["symbol"] for item in estilos.get("unknown_assets", [])],
        "retorno": {
            "nominal": retorno.get("expected_return_pct"),
            "real": retorno.get("real_expected_return_pct"),
            "bloques": [
                {
                    "label": BUCKET_LABELS.get(row.get("bucket_key"), row.get("label")),
                    "peso": row.get("weight_pct"),
                    "retorno": row.get("expected_return_pct"),
                    "aporte": row.get("contribution_relative_pct"),
                    "origen": _reference_label(row.get("basis_reference")),
                }
                for row in retorno.get("bucket_rows", [])
            ],
        },
    }


def _build_volatilidad(riesgo: Dict) -> Dict | None:
    """`sin_diversificar` es la que tendria la cartera si todos los activos se movieran a la par."""
    total = riesgo.get("portfolio_volatility_proxy")
    sin_diversificar = riesgo.get("undiversified_volatility")
    if total is None or sin_diversificar is None:
        return None
    return {"total": total, "sin_diversificar": sin_diversificar, "ayuda": sin_diversificar - total}


def _build_impact_row(row: Dict) -> Dict:
    sector = row.get("top_sector") or {}
    return {
        "label": row.get("label"),
        "description": row.get("description"),
        "pct": row.get("total_impact_pct"),
        "monto": row.get("total_impact_money"),
        "sector": sector.get("key") if (sector.get("impact_money") or 0) < 0 else None,
    }


def _worst_assets(by_asset: List[Dict]) -> List[Dict]:
    """El servicio los entrega por tamanio de la posicion, no por perdida."""
    losers = [item for item in by_asset if (item.get("estimated_impact_money") or 0) < 0]
    return sorted(losers, key=lambda item: item["estimated_impact_money"])[:WORST_ASSETS_LIMIT]


def _reference_label(reference: str | None) -> str:
    return REFERENCE_LABELS.get(str(reference or "").split(":", 1)[0], "-")

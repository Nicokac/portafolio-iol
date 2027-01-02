"""Filtros para mostrar en castellano los códigos internos y las variaciones de Planeación."""

from django import template

register = template.Library()

CODE_LABELS = {
    # Señales que suman o restan puntaje a un bloque.
    "carry_income_bias": "Aporta renta periódica",
    "country_risk_overconcentration": "Riesgo país concentrado",
    "diversification_needed": "Falta diversificar",
    "expected_return_bucket_preferred": "Buen retorno esperado",
    "expected_return_liquidity_drag": "Exceso de liquidez",
    "expected_return_real_weak": "Retorno real débil",
    "factor_concentration_excessive": "Pocos estilos de inversión",
    "factor_defensive_gap": "Faltan activos defensivos",
    "factor_dividend_gap": "Faltan activos con dividendos",
    "factor_growth_excess": "Exceso de acciones de crecimiento",
    "factor_value_gap": "Faltan acciones de valor",
    "passive_income_preference": "Preferencia por ingresos pasivos",
    "scenario_vulnerability_argentina": "Vulnerable a una crisis argentina",
    "scenario_vulnerability_tech": "Vulnerable a una caída tecnológica",
    "stress_fragility_high": "Fragilidad alta",
    "stress_fragility_local_crisis": "Frágil ante una crisis local",
    # Origen de cada señal.
    "expected_return": "retorno esperado",
    "factor_exposure": "estilos de inversión",
    "monthly_allocation_mvp": "regla general",
    "recommendation_engine": "recomendaciones",
    "risk_contribution": "riesgo por activo",
    "scenario_analysis": "escenarios",
    "stress_fragility": "pruebas de estrés",
    # Motivos del ranking de activos.
    "block_match": "Pertenece al bloque sugerido",
    "defensive_sector_match": "Sector defensivo",
    "dividend_profile": "Paga dividendos",
    "stable_global_exposure": "Índice global estable",
    "local_fixed_income_match": "Renta fija local",
    "emerging_diversification": "Diversifica en emergentes",
    "tactical_liquidity_match": "Liquidez",
    "geographic_diversification": "Diversifica por país",
    "low_risk_contribution": "Suma poco riesgo",
    "high_risk_contribution": "Suma mucho riesgo",
    "worst_crisis_helps": "Cae menos que tu cartera en la peor crisis",
    "worst_crisis_hurts": "Cae más que tu cartera en la peor crisis",
    # Estilos de inversión.
    "growth": "Crecimiento",
    "value": "Valor",
    "quality": "Calidad",
    "dividend": "Dividendos",
    "defensive": "Defensivo",
    "cyclical": "Cíclico",
    # Estados del seguimiento.
    "tension": "tensión",
    "no_baseline": "Sin plan de referencia",
    "aligned": "Alineada",
    "pending": "Pendiente",
    "ready": "Lista",
    "review": "Para revisar",
    "watch": "En observación",
}


@register.filter(name="codigo_claro")
def codigo_claro(value):
    """Traduce un código interno; los textos que no son códigos quedan como están."""
    text = str(value or "").strip()
    if not text:
        return "-"
    code = text.split(":", 1)[0]
    if code in CODE_LABELS:
        return CODE_LABELS[code]
    return text if " " in text else text.replace("_", " ")


@register.filter(name="variacion")
def variacion(value):
    """Variación con signo y coma decimal: 0.03 -> +0,03."""
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        return "-"
    if number == 0:
        return "0,00"
    return f"{number:+.2f}".replace(".", ",")

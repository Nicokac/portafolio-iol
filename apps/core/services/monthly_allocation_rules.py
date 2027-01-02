from __future__ import annotations

from decimal import Decimal

from apps.core.services.analytics_v2.helpers import get_loss_pct


def _format_pct(value) -> str:
    return f"{float(value):.2f}%".replace(".", ",")


def build_candidate_map(candidate_blocks: dict[str, dict]) -> dict[str, dict]:
    candidates = {}
    for bucket, config in candidate_blocks.items():
        candidates[bucket] = {
            "bucket": bucket,
            "label": config["label"],
            "score": Decimal("0"),
            "reasons": [],
            "score_breakdown": {
                "positive_signals": [],
                "negative_signals": [],
                "notes": "El puntaje suma y resta estas señales.",
            },
            "blocked": False,
        }
    boost(
        candidates,
        "dividend",
        Decimal("0.5"),
        "favorece ingresos pasivos cuando no hay penalización dominante",
        signal="passive_income_preference",
        source="monthly_allocation_mvp",
    )
    boost(
        candidates,
        "fixed_income_ar",
        Decimal("0.25"),
        "aporta carry y generación de renta si el bloque local no está penalizado",
        signal="carry_income_bias",
        source="monthly_allocation_mvp",
    )
    return candidates


def apply_factor_rules(candidates: dict, analytics: dict) -> None:
    factor_result = analytics.get("factor_result", {})
    underrepresented = [str(item).strip().lower() for item in factor_result.get("underrepresented_factors", [])]
    dominant_factor = str(factor_result.get("dominant_factor") or "").strip().lower()

    if "defensive" in underrepresented:
        boost(candidates, "defensive", Decimal("3"), "cubre la falta de exposición defensiva", signal="factor_defensive_gap", source="factor_exposure")
        boost(candidates, "dividend", Decimal("1"), "complementa el sesgo defensivo faltante", signal="diversification_needed", source="factor_exposure")
    if "dividend" in underrepresented:
        boost(candidates, "dividend", Decimal("3"), "cubre la falta de exposición a dividendos", signal="factor_dividend_gap", source="factor_exposure")
    if "value" in underrepresented:
        boost(candidates, "dividend", Decimal("1"), "agrega sesgo value vía activos orientados a renta", signal="factor_value_gap", source="factor_exposure")
        boost(candidates, "fixed_income_ar", Decimal("0.75"), "refuerza un bloque de carry estructural", signal="factor_value_gap", source="factor_exposure")
    if dominant_factor == "growth":
        boost(candidates, "defensive", Decimal("1.5"), "reduce la dependencia de acciones de crecimiento, que hoy dominan la cartera", signal="factor_growth_excess", source="factor_exposure")
        boost(candidates, "dividend", Decimal("1"), "equilibra el sesgo a crecimiento con renta", signal="factor_growth_excess", source="factor_exposure")


def apply_expected_return_rules(candidates: dict, analytics: dict) -> None:
    result = analytics.get("expected_return_result", {})
    bucket_rows = sorted(
        [item for item in result.get("by_bucket", []) if item.get("bucket_key") in {"equity_beta", "fixed_income_ar", "liquidity_ars"}],
        key=lambda item: float(item.get("expected_return_pct") or -9999),
        reverse=True,
    )
    top_bucket_key = bucket_rows[0].get("bucket_key") if bucket_rows else None

    for item in bucket_rows:
        bucket_key = item.get("bucket_key")
        expected_return_pct = item.get("expected_return_pct")
        if expected_return_pct is None or float(expected_return_pct) <= 0:
            continue

        bonus = Decimal("2.5") if bucket_key == top_bucket_key else Decimal("1.25")
        if bucket_key == "equity_beta":
            boost(candidates, "global_index", bonus, f"la renta variable muestra la mejor referencia de retorno ({_format_pct(expected_return_pct)})", signal="expected_return_bucket_preferred", source="expected_return")
        elif bucket_key == "fixed_income_ar":
            boost(candidates, "fixed_income_ar", bonus, f"renta fija AR muestra referencia estructural positiva ({_format_pct(expected_return_pct)})", signal="expected_return_bucket_preferred", source="expected_return")
        elif bucket_key == "liquidity_ars":
            boost(candidates, "liquidity_ars", Decimal("0.5"), f"liquidez táctica mantiene retorno estructural positivo ({_format_pct(expected_return_pct)})", signal="expected_return_bucket_preferred", source="expected_return")

    if result.get("real_expected_return_pct") is not None and float(result["real_expected_return_pct"]) < 0:
        boost(candidates, "dividend", Decimal("0.75"), "busca mejorar el perfil de retorno real con renta", signal="expected_return_real_weak", source="expected_return")
        boost(candidates, "global_index", Decimal("0.75"), "compensa retorno real débil del mix actual", signal="expected_return_real_weak", source="expected_return")


def apply_risk_and_stress_rules(candidates: dict, avoided_blocks: dict, analytics: dict) -> None:
    risk_result = analytics.get("risk_result", {})
    stress_result = analytics.get("stress_result", {})
    tech_scenario = analytics.get("tech_scenario", {})
    argentina_scenario = analytics.get("argentina_scenario", {})

    top_sector = str(((risk_result.get("by_sector") or [{}])[0]).get("key", "")).lower()
    top_country = str(((risk_result.get("by_country") or [{}])[0]).get("key", "")).lower()

    if "tecnolog" in top_sector or "tech" in top_sector:
        avoided_blocks["tech_growth"] = {
            "bucket": "tech_growth",
            "label": "Tecnología / crecimiento",
            "reason": "ya domina el riesgo relativo actual y no conviene ampliarlo con capital incremental",
        }
        boost(candidates, "defensive", Decimal("1.5"), "compensa sobreconcentración actual en tecnología", signal="diversification_needed", source="risk_contribution")
        boost(candidates, "dividend", Decimal("1"), "reduce la dependencia de tecnología y crecimiento", signal="diversification_needed", source="risk_contribution")

    if "argentina" in top_country:
        avoided_blocks["argentina_local"] = {
            "bucket": "argentina_local",
            "label": "Argentina / bloque local",
            "reason": "ya concentra una parte alta del riesgo actual y conviene evitar ampliarlo con el nuevo aporte",
        }
        penalize(candidates, "fixed_income_ar", Decimal("3"), "el bloque argentino ya domina riesgo país o concentración geográfica", signal="country_risk_overconcentration", source="risk_contribution", block=True)
        boost(candidates, "global_index", Decimal("1.5"), "diversifica fuera del bloque local dominante", signal="diversification_needed", source="risk_contribution")
        boost(candidates, "emerging", Decimal("1"), "agrega diversificación fuera de Argentina", signal="diversification_needed", source="risk_contribution")

    if float(tech_scenario.get("total_impact_pct") or 0.0) <= -8.0:
        avoided_blocks.setdefault("tech_shock", {"bucket": "tech_shock", "label": "Bloque tecnológico", "reason": "una caída del sector tecnológico sigue siendo una fuente relevante de pérdida"})
        boost(candidates, "defensive", Decimal("1.5"), "amortigua una caída del sector tecnológico", signal="scenario_vulnerability_tech", source="scenario_analysis")
        boost(candidates, "dividend", Decimal("0.75"), "favorece un sesgo menos procíclico", signal="scenario_vulnerability_tech", source="scenario_analysis")

    if float(argentina_scenario.get("total_impact_pct") or 0.0) <= -6.0:
        avoided_blocks.setdefault("argentina_stress", {"bucket": "argentina_stress", "label": "Argentina (escenario adverso)", "reason": "un escenario adverso local ya genera pérdida material en la cartera actual"})
        penalize(candidates, "fixed_income_ar", Decimal("2"), "el escenario local sigue siendo demasiado severo para ampliar el bloque argentino", signal="scenario_vulnerability_argentina", source="scenario_analysis", block=True)
        boost(candidates, "global_index", Decimal("1"), "mueve el aporte hacia diversificación internacional", signal="diversification_needed", source="scenario_analysis")

    vulnerable_country = str(((stress_result.get("vulnerable_countries") or [{}])[0]).get("key", "")).lower()
    if "argentina" in vulnerable_country or get_loss_pct(stress_result) <= -12.0:
        avoided_blocks.setdefault("local_crisis", {"bucket": "local_crisis", "label": "Argentina (fragilidad local)", "reason": "la crisis local severa sigue explicando una fragilidad alta del portafolio"})
        penalize(candidates, "fixed_income_ar", Decimal("2"), "la fragilidad local actual hace prudente no reforzar el bloque argentino", signal="stress_fragility_local_crisis", source="stress_fragility", block=True)
        boost(candidates, "defensive", Decimal("2"), "reduce la fragilidad en escenarios extremos", signal="stress_fragility_high", source="stress_fragility")
        boost(candidates, "dividend", Decimal("1"), "mejora resiliencia y flujo pasivo", signal="stress_fragility_high", source="stress_fragility")


def is_liquidity_excess(recommendation: dict) -> bool:
    recommendation_type = str(recommendation.get("tipo") or "").lower()
    return "expected_return_liquidity_drag" in recommendation_type or recommendation_type == "liquidez_excesiva"


def apply_recommendation_rules(candidates: dict, avoided_blocks: dict, analytics: dict) -> None:
    for recommendation in analytics.get("recommendations", []):
        recommendation_type = str(recommendation.get("tipo") or "").lower()
        evidence = recommendation.get("evidence") or {}

        if is_liquidity_excess(recommendation):
            penalize(candidates, "liquidity_ars", Decimal("4"), "la liquidez ya baja el retorno esperado", signal="expected_return_liquidity_drag", source="recommendation_engine", block=True)
            boost(candidates, "global_index", Decimal("1"), "redirige flujos desde liquidez excedente", signal="expected_return_liquidity_drag", source="recommendation_engine")
            boost(candidates, "defensive", Decimal("1"), "usa el nuevo capital para diversificar en lugar de dejarlo en caja", signal="expected_return_liquidity_drag", source="recommendation_engine")
            boost(candidates, "dividend", Decimal("1"), "convierte caja excedente en renta potencial", signal="expected_return_liquidity_drag", source="recommendation_engine")

        if "factor_defensive_gap" in recommendation_type:
            boost(candidates, "defensive", Decimal("3"), "las recomendaciones marcan falta de activos defensivos", signal="factor_defensive_gap", source="recommendation_engine")

        if "factor_dividend_gap" in recommendation_type:
            boost(candidates, "dividend", Decimal("3"), "las recomendaciones marcan falta de activos con dividendos", signal="factor_dividend_gap", source="recommendation_engine")

        if "factor_concentration_excessive" in recommendation_type:
            boost(candidates, "defensive", Decimal("1"), "reduce concentración factorial excesiva", signal="factor_concentration_excessive", source="recommendation_engine")
            boost(candidates, "dividend", Decimal("1"), "agrega otro estilo complementario", signal="factor_concentration_excessive", source="recommendation_engine")
            boost(candidates, "emerging", Decimal("1"), "amplía las fuentes de diversificación", signal="factor_concentration_excessive", source="recommendation_engine")

        if "risk_concentration_tech" in recommendation_type or "scenario_vulnerability_tech" in recommendation_type:
            avoided_blocks.setdefault("tech_growth", {"bucket": "tech_growth", "label": "Tecnología / crecimiento", "reason": "las señales priorizadas sugieren no reforzar el bloque tecnológico con nuevos aportes"})

        if "risk_concentration_argentina" in recommendation_type or "concentracion_argentina_alta" in recommendation_type:
            avoided_blocks.setdefault("argentina_local", {"bucket": "argentina_local", "label": "Argentina / bloque local", "reason": "las señales priorizadas indican que el riesgo país ya es material"})
            penalize(candidates, "fixed_income_ar", Decimal("2"), "las recomendaciones piden bajar la dependencia de Argentina", signal="country_risk_overconcentration", source="recommendation_engine", block=True)

        if "stress_fragility_high" in recommendation_type or "stress_sector_fragility" in recommendation_type:
            boost(candidates, "defensive", Decimal("1.5"), "mitiga la fragilidad alta que muestran las pruebas de estrés", signal="stress_fragility_high", source="recommendation_engine")
            boost(candidates, "dividend", Decimal("1"), "agrega resiliencia adicional al aporte", signal="stress_fragility_high", source="recommendation_engine")

        if "country_risk_overconcentration" in recommendation_type:
            country = str(evidence.get("country", "")).strip()
            if country:
                avoided_blocks.setdefault(
                    f"country:{country.lower()}",
                    {
                        "bucket": f"country:{country.lower()}",
                        "label": country,
                        "reason": "ese país ya explica más riesgo que peso patrimonial en la cartera actual",
                    },
                )


def boost(
    candidates: dict,
    bucket: str,
    points: Decimal,
    reason: str,
    *,
    signal: str,
    source: str,
) -> None:
    candidate = candidates.get(bucket)
    if not candidate:
        return
    _add_signal(candidate, "positive_signals", points, reason, signal=signal, source=source)


def penalize(
    candidates: dict,
    bucket: str,
    points: Decimal,
    reason: str,
    *,
    signal: str,
    source: str,
    block: bool = False,
) -> None:
    candidate = candidates.get(bucket)
    if not candidate:
        return
    _add_signal(candidate, "negative_signals", points, reason, signal=signal, source=source)
    candidate["blocked"] = candidate["blocked"] or block


def _add_signal(candidate: dict, kind: str, points: Decimal, reason: str, *, signal: str, source: str) -> None:
    """Suma o resta una señal. Si otra fuente ya trajo el mismo motivo, cuenta solo la de mayor peso."""
    sign = 1 if kind == "positive_signals" else -1
    signals = candidate["score_breakdown"][kind]
    row = {"signal": signal, "impact": f"{float(points * sign):+.2f}", "source": source, "reason": reason}
    repeated = next((item for item in signals if item["signal"] == signal), None)
    if repeated is None:
        signals.append(row)
        candidate["reasons"].append(reason)
        candidate["score"] += points * sign
        return
    previous = abs(Decimal(repeated["impact"]))
    if points > previous:
        candidate["score"] += (points - previous) * sign
        candidate["reasons"][candidate["reasons"].index(repeated["reason"])] = reason
        repeated.update(row)


def select_recommended_candidates(candidates: dict[str, dict], *, max_recommended_blocks: int) -> list[dict]:
    eligible = [
        candidate
        for candidate in candidates.values()
        if candidate["score"] > 0 and not candidate["blocked"]
    ]
    return sorted(
        eligible,
        key=lambda item: (item["score"], item["label"]),
        reverse=True,
    )[: max_recommended_blocks]


def should_use_liquidity_fallback(analytics: dict, avoided_blocks: dict[str, dict]) -> bool:
    underrepresented = analytics.get("factor_result", {}).get("underrepresented_factors") or []
    positive_expected_buckets = [
        item
        for item in analytics.get("expected_return_result", {}).get("by_bucket", [])
        if item.get("expected_return_pct") is not None and float(item.get("expected_return_pct") or 0.0) > 0
    ]
    severe_overload = len(avoided_blocks) >= 2
    return severe_overload and not underrepresented and not positive_expected_buckets


def fallback_liquidity_candidate(*, liquidity_label: str) -> dict:
    return {
        "bucket": "liquidity_ars",
        "label": liquidity_label,
        "score": Decimal("1"),
        "reasons": [
            "ningún bloque de inversión sale claramente favorecido; se preserva liquidez táctica"
        ],
        "score_breakdown": {
            "positive_signals": [
                {
                    "signal": "fallback_liquidity_preservation",
                    "impact": "+1.00",
                    "source": "monthly_allocation_mvp",
                    "reason": "no hay bloques positivos claros y se preserva flexibilidad táctica",
                }
            ],
            "negative_signals": [],
            "notes": "Opción prudente cuando ningún bloque de inversión sale claramente favorecido.",
        },
        "blocked": False,
    }

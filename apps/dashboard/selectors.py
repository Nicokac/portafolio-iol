from typing import Dict, List
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
from urllib.parse import urlencode
import pandas as pd
from django.core.cache import cache
from django.db.models import Max, Sum
from django.urls import reverse
from django.utils import timezone

from apps.portafolio_iol.selectors import build_portafolio_row
from apps.operaciones_iol.moneda import get_usd_symbols
from apps.portafolio_iol.models import ActivoPortafolioSnapshot, PortfolioSnapshot
from apps.core.config.parametros_benchmark import ParametrosBenchmark
from apps.core.models import Alert, BenchmarkSnapshot, MacroSeriesSnapshot, PortfolioParameters
from apps.core.services.iol_historical_price_service import IOLHistoricalPriceService
from apps.core.services.iol_fci_catalog_service import IOLFCICatalogService
from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    get_usd_ars_rate,
    has_usd_positions,
)
from apps.core.services.actualizacion_service import get_ultima_actualizacion_automatica
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.data_quality.snapshot_integrity import SnapshotIntegrityService
from apps.core.services.dolar_history import get_dolar
from apps.core.services.flujos_externos import get_cobertura, get_flujos, get_intereses_caucion
from apps.core.services.ganancias_activos import (
    get_cobros,
    get_ganancias,
    get_ganancias_desde_inicio,
    medir_ganancia_en_pesos,
)
from apps.core.services.ganancias_mensuales import get_ganancias_mensuales
from apps.core.services.patrimonio_history import build_patrimonio_series
from apps.core.services.patrimonio_reconstruido import get_patrimonio_desde_inicio
from apps.core.services.iol_mep_service import IOLMEPService
from apps.core.services.finviz import (
    FinvizOpportunityWatchlistService,
    FinvizPortfolioOverlayService,
    FinvizScoringService,
)
from apps.core.services.retornos_activos import get_precios_historicos, sin_cambios_de_ratio
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.core.services.candidate_asset_ranking_service import CandidateAssetRankingService
from apps.core.services.incremental_proposal_contracts import (
    build_incremental_purchase_plan_summary,
    normalize_incremental_proposal_payload,
)
from apps.core.services.incremental_portfolio_simulator import IncrementalPortfolioSimulator
from apps.core.services.incremental_proposal_history_service import IncrementalProposalHistoryService
from apps.core.services.monthly_allocation_service import MonthlyAllocationService
from apps.core.services.analytics_v2 import (
    AnalyticsExplanationService,
    CovarianceAwareRiskContributionService,
    ExpectedReturnService,
    FactorExposureService,
    LocalMacroSignalsService,
    RiskContributionService,
    ScenarioCatalogService,
    ScenarioAnalysisService,
    StressCatalogService,
    StressFragilityService,
)
from apps.dashboard.decision_engine import (
    _build_decision_engine_query_stamp,
    _build_decision_expected_impact,
    _build_decision_macro_state,
    _build_decision_portfolio_state,
    _build_decision_recommendation_context,
    _build_decision_strategy_bias,
    _build_manual_incremental_execution_readiness,
    _build_manual_incremental_execution_readiness_summary,
    _compute_decision_confidence,
    _compute_decision_score,
    _manual_execution_readiness_rank,
)
from apps.dashboard.decision_messaging import (
    _build_decision_explanation,
    _build_decision_tracking_payload,
)
from apps.dashboard.decision_engine_utils import _coerce_optional_float
from apps.dashboard.decision_recommendation import (
    _build_decision_preferred_proposal,
    _build_decision_recommendation,
    _build_decision_suggested_assets,
)
from apps.dashboard.decision_execution import (
    _annotate_preferred_proposal_with_execution_quality,
    _build_decision_action_suggestions,
    _build_decision_execution_gate,
    _build_decision_market_history_signal,
    _build_decision_operation_execution_signal,
    _build_decision_parking_signal,
)
from apps.dashboard.incremental_comparators import (
    _build_comparable_candidate_blocks,
    _build_incremental_comparator_activity_summary,
    _build_incremental_comparator_hidden_inputs,
    _build_incremental_comparator_summary,
    _build_incremental_readiness_filter_metadata,
    _build_incremental_readiness_filter_options,
    _build_manual_incremental_comparison_form_state,
    _build_planeacion_aportes_reset_url,
    _build_preferred_incremental_explanation,
    _build_preferred_proposal_context,
    _build_runner_up_purchase_plan,
    _build_split_largest_block_purchase_plan,
    _build_top_candidate_purchase_plan,
    _coerce_manual_amount,
    _ensure_incremental_comparator_display_summary,
    _extract_best_incremental_proposal,
    _format_incremental_readiness_filter_label,
    _normalize_incremental_proposal_item,
    _normalize_incremental_readiness_filter,
    _preferred_source_priority_rank,
    _query_param_value,
    _resolve_manual_incremental_operational_tiebreak,
    _score_incremental_simulation,
)
from apps.dashboard.incremental_future_purchases import (
    get_incremental_manual_decision_summary,
    get_incremental_proposal_tracking_baseline,
)
from apps.dashboard.incremental_reactivation_workflow import (
    _build_incremental_reactivation_vs_backlog_summary,
    get_incremental_reactivation_summary,
)
from apps.dashboard.incremental_future_purchase_workflow import (
    _annotate_incremental_future_purchase_recommended_items,
    _build_incremental_future_purchase_shortlist,
    _build_incremental_future_purchase_source_guidance,
    _build_incremental_future_purchase_workflow_summary,
)
from apps.dashboard.analytics_v2_builders import (
    build_analytics_v2_dashboard_summary,
    build_expected_return_detail,
    build_factor_exposure_detail,
    build_risk_contribution_detail,
    build_scenario_analysis_detail,
    build_stress_fragility_detail,
    resolve_active_risk_contribution_result,
)
from apps.dashboard.operation_execution import (
    build_operation_execution_feature_context as _build_operation_execution_feature_context,
    classify_observed_operation_cost,
    classify_operation_type,
    get_effective_operation_amount,
)
from apps.dashboard.historical_rebalance import (
    build_evolucion_historica,
    build_portafolio_clasificado_fecha,
    build_senales_rebalanceo,
    get_objetivos_rebalanceo as _historical_get_objetivos_rebalanceo,
    mapear_sector_a_categoria as _historical_mapear_sector_a_categoria,
)
from apps.dashboard.market_signals import (
    build_market_snapshot_feature_context,
    build_market_snapshot_history_feature_context,
    build_portfolio_parking_feature_context,
)
from apps.dashboard.portfolio_distribution import (
    _aggregate_sector_labels,
    _is_technology_sector,
    _normalize_account_currency,
    build_concentracion_from_distribucion,
    build_concentracion_patrimonial,
    build_concentracion_sectorial,
    build_distribucion_moneda,
    build_distribucion_moneda_operativa,
    build_distribucion_pais,
    build_distribucion_sector,
    build_distribucion_tipo_patrimonial,
    build_resumen_cash_distribution_by_country,
)
from apps.dashboard.portfolio_risk import (
    build_riesgo_portafolio_detallado,
)
from apps.dashboard.estado_datos import build_estado_datos, build_fila
from apps.dashboard.objetivos_page import build_posiciones_simulables, simular_operacion
from apps.dashboard.portfolio_analytics import build_analytics_mensual
from apps.dashboard.incremental_simulation import (
    get_candidate_asset_ranking,
    get_candidate_incremental_portfolio_comparison,
    get_candidate_split_incremental_portfolio_comparison,
    get_incremental_portfolio_simulation,
    get_incremental_portfolio_simulation_comparison,
    get_manual_incremental_portfolio_simulation_comparison,
    get_monthly_allocation_plan,
    get_operation_execution_feature_context,
    get_preferred_incremental_portfolio_proposal,
)
from apps.dashboard.incremental_backlog import (
    get_incremental_adoption_checklist,
    get_incremental_backlog_front_summary,
    get_incremental_backlog_operational_semaphore,
    get_incremental_backlog_prioritization,
    get_incremental_baseline_drift,
    get_incremental_decision_executive_summary,
    get_incremental_followup_executive_summary,
    get_incremental_pending_backlog_vs_baseline,
    get_incremental_proposal_history,
)
from apps.dashboard.incremental_planeacion import (
    get_decision_engine_summary,
    get_planeacion_incremental_context,
)
from apps.dashboard.portfolio_enrichment import (
    build_portafolio_enriquecido,
    build_dashboard_kpis as _build_dashboard_kpis,
    extract_resumen_cash_components,
    build_liquidity_contract_summary,
    build_portfolio_scope_summary,
)
from apps.dashboard.portfolio_table import build_cartera_rows
from apps.dashboard.evolucion_page import MESES_RIESGO, build_evolucion_page, build_riesgo_mensual
from apps.dashboard.ganancias_page import (
    build_ganancias_desde_inicio,
    build_ganancias_periodos,
    build_ganancias_por_mes,
)
from apps.dashboard.risk_page import build_riesgo_page
from apps.parametros.models import ParametroActivo
from apps.dashboard.strategy_summary import (
    build_composicion,
    build_objetivos_sector,
    build_objetivos,
    build_objetivos_tras_aporte,
    get_fragility_level,
)
from apps.dashboard.selector_cache import (
    _get_cached_selector_result,
    _safe_percentage,
)
from apps.dashboard.dashboard_overview import (
    build_current_enriched_portfolio,
    build_dashboard_kpis_payload,
    build_distribucion_moneda_operativa_payload,
    build_distribucion_moneda_payload,
    build_distribucion_pais_payload,
    build_distribucion_sector_payload,
    build_distribucion_tipo_patrimonial_payload,
    build_macro_local_context_payload,
    build_riesgo_portafolio_detallado_payload,
    fetch_latest_portafolio_data,
    fetch_latest_resumen_data,
)


def get_latest_portafolio_data() -> List[ActivoPortafolioSnapshot]:
    """Obtiene los datos más recientes del portafolio, valuados en pesos."""
    portafolio = fetch_latest_portafolio_data()
    if not has_usd_positions(portafolio):
        return portafolio
    cotizacion = get_usd_ars_rate(get_latest_resumen_data())
    convert_usd_positions_to_ars(portafolio, cotizacion)
    return medir_ganancia_en_pesos(portafolio) if cotizacion else portafolio


def get_latest_resumen_data() -> List:
    """Obtiene los datos más recientes del resumen de cuenta."""
    return fetch_latest_resumen_data()


def get_market_snapshot_feature_context(*, top_limit: int = 5) -> Dict:
    def build():
        service = IOLHistoricalPriceService()
        payload = service.get_cached_current_portfolio_market_snapshot() or {}
        cached_rows = payload.get("rows") or []
        summary = payload.get("summary") or service.summarize_market_snapshot_rows(cached_rows)
        refreshed_at_label = service._format_snapshot_datetime(payload.get("refreshed_at"))
        plazo_comparison = payload.get("plazo_comparison") or service.build_current_portfolio_market_plazo_comparison_payload(
            limit=max(int(top_limit or 0), 5)
        )

        return build_market_snapshot_feature_context(
            payload={
                **payload,
                "_has_cached_snapshot": bool(payload),
                "summary": summary,
                "refreshed_at_label": refreshed_at_label,
                "plazo_comparison": plazo_comparison,
            },
            relevant_positions=get_portafolio_enriquecido_actual()["inversion"],
            top_limit=top_limit,
        )

    return _get_cached_selector_result(f"market_snapshot_feature:{int(top_limit or 0)}", build)

def get_market_snapshot_history_feature_context(*, top_limit: int = 5, lookback_days: int = 7) -> Dict:
    def build():
        service = IOLHistoricalPriceService()
        history_rows = service.get_recent_market_history_rows(lookback_days=lookback_days)
        summary = service.summarize_recent_market_history_rows(history_rows)
        return build_market_snapshot_history_feature_context(
            history_rows=history_rows,
            summary=summary,
            current_portafolio=get_portafolio_enriquecido_actual(),
            top_limit=top_limit,
            lookback_days=lookback_days,
        )

    return _get_cached_selector_result(f"market_snapshot_history_feature:{int(lookback_days)}", build)

def get_portfolio_parking_feature_context(*, top_limit: int = 5) -> Dict:
    def build():
        return build_portfolio_parking_feature_context(
            portafolio=get_portafolio_enriquecido_actual(),
            top_limit=top_limit,
            safe_percentage=_safe_percentage,
        )

    return _get_cached_selector_result("portfolio_parking_feature", build)

def get_portafolio_enriquecido_actual() -> Dict[str, List[Dict]]:
    """Obtiene el portafolio actual enriquecido con metadata, separado en liquidez e inversion."""
    def build():
        return build_current_enriched_portfolio(
            get_latest_portafolio_data_fn=get_latest_portafolio_data,
            build_portafolio_enriquecido_fn=build_portafolio_enriquecido,
            get_fci_profiles_by_symbols_fn=IOLFCICatalogService().get_profiles_for_symbols,
            get_mep_quotes_by_symbols_fn=IOLMEPService().get_mep_quotes_by_symbols,
        )

    return _get_cached_selector_result("portafolio_enriquecido_actual", build)


def _get_activos_invertidos() -> List[Dict]:

    return get_portafolio_enriquecido_actual()['inversion']


def _get_activos_valorizados_con_metadata() -> List[Dict]:
    portafolio = get_portafolio_enriquecido_actual()
    return portafolio['liquidez'] + portafolio['fci_cash_management'] + portafolio['inversion']



_extract_resumen_cash_components = extract_resumen_cash_components


def get_dashboard_kpis() -> Dict:
    """Calcula los KPIs principales del dashboard con metricas separadas por categoria."""
    def build():
        return build_dashboard_kpis_payload(
            get_latest_portafolio_data_fn=get_latest_portafolio_data,
            get_latest_resumen_data_fn=get_latest_resumen_data,
            get_portafolio_enriquecido_actual_fn=get_portafolio_enriquecido_actual,
            build_dashboard_kpis_fn=lambda portafolio, clasificado, resumen: _build_dashboard_kpis(
                portafolio,
                clasificado,
                resumen,
                usd_ars_rate=get_usd_ars_rate(resumen),
            ),
        )

    return _get_cached_selector_result("dashboard_kpis", build)


def get_macro_local_context(total_iol: float | None = None) -> Dict:
    """Obtiene contexto macro local persistido para enriquecer el analisis."""

    def build():
        usd_ars_rate = get_dashboard_kpis().get('usd_ars_rate') if total_iol is not None else None
        return build_macro_local_context_payload(total_iol=total_iol, usd_ars_rate=usd_ars_rate)

    total_stamp = round(float(total_iol), 2) if total_iol is not None else "none"
    return _get_cached_selector_result(f"macro_local_context:{total_stamp}", build)


def get_liquidity_contract_summary(kpis: Dict | None = None) -> Dict:
    """Normaliza el contrato de liquidez para consumidores heredados."""
    kpis = kpis or get_dashboard_kpis()
    return build_liquidity_contract_summary(kpis)



def get_distribucion_sector(base: str = 'total_activos') -> Dict[str, float]:
    return build_distribucion_sector_payload(
        get_activos_invertidos_fn=_get_activos_invertidos,
        get_activos_valorizados_con_metadata_fn=_get_activos_valorizados_con_metadata,
        base=base,
        build_distribucion_sector_fn=build_distribucion_sector,
    )


def get_distribucion_pais(base: str = 'portafolio_invertido') -> Dict[str, float]:
    return build_distribucion_pais_payload(
        get_activos_invertidos_fn=_get_activos_invertidos,
        get_activos_valorizados_con_metadata_fn=_get_activos_valorizados_con_metadata,
        get_latest_resumen_data_fn=get_latest_resumen_data,
        build_resumen_cash_distribution_by_country_fn=lambda resumen: build_resumen_cash_distribution_by_country(
            resumen,
            usd_ars_rate=get_usd_ars_rate(resumen),
        ),
        base=base,
        build_distribucion_pais_fn=build_distribucion_pais,
    )


def get_distribucion_tipo_patrimonial(base: str = 'total_activos') -> Dict[str, float]:
    return build_distribucion_tipo_patrimonial_payload(
        get_activos_invertidos_fn=_get_activos_invertidos,
        get_activos_valorizados_con_metadata_fn=_get_activos_valorizados_con_metadata,
        base=base,
        build_distribucion_tipo_patrimonial_fn=build_distribucion_tipo_patrimonial,
    )


def get_distribucion_moneda() -> Dict[str, float]:
    return build_distribucion_moneda_payload(
        get_latest_portafolio_data_fn=get_latest_portafolio_data,
        get_latest_resumen_data_fn=get_latest_resumen_data,
        build_distribucion_moneda_fn=lambda *, portafolio, resumen: build_distribucion_moneda(
            portafolio=portafolio,
            resumen=resumen,
            usd_ars_rate=get_usd_ars_rate(resumen),
        ),
    )


def get_distribucion_moneda_operativa() -> Dict[str, float]:
    return build_distribucion_moneda_operativa_payload(
        get_latest_portafolio_data_fn=get_latest_portafolio_data,
        get_latest_resumen_data_fn=get_latest_resumen_data,
        build_distribucion_moneda_operativa_fn=lambda *, portafolio, resumen: build_distribucion_moneda_operativa(
            portafolio=portafolio,
            resumen=resumen,
            usd_ars_rate=get_usd_ars_rate(resumen),
        ),
    )


def get_concentracion_patrimonial() -> Dict[str, float]:
    return build_concentracion_patrimonial(kpis=get_dashboard_kpis())


def get_concentracion_sectorial() -> Dict[str, float]:
    return build_concentracion_sectorial(
        portafolio_inversion=get_portafolio_enriquecido_actual()['inversion']
    )


def get_concentracion_sector() -> Dict[str, float]:
    return build_concentracion_from_distribucion(get_distribucion_sector(base='portafolio_invertido'))


def get_concentracion_sector_agregado() -> Dict[str, float]:
    return build_concentracion_from_distribucion(
        _aggregate_sector_labels(get_distribucion_sector(base='portafolio_invertido'))
    )


def get_concentracion_pais(base: str = 'portafolio_invertido') -> Dict[str, float]:
    return build_concentracion_from_distribucion(get_distribucion_pais(base=base))


def get_concentracion_tipo_patrimonial(base: str = 'total_activos') -> Dict[str, float]:
    return build_concentracion_from_distribucion(get_distribucion_tipo_patrimonial(base=base))


def get_concentracion_moneda() -> Dict[str, float]:
    return build_concentracion_from_distribucion(get_distribucion_moneda())


def get_concentracion_moneda_operativa() -> Dict[str, float]:
    return build_concentracion_from_distribucion(get_distribucion_moneda_operativa())


def get_implicit_fx_summary() -> Dict:
    inversion = get_portafolio_enriquecido_actual()['inversion']
    relevant_positions = [
        item for item in inversion
        if getattr(item.get('activo'), 'tipo', '') == 'CEDEARS'
    ]
    return IOLMEPService().build_implicit_fx_summary(relevant_positions=relevant_positions)


def get_finviz_candidate_shortlist(limit: int = 5) -> Dict:
    def build():
        return FinvizScoringService().build_latest_shortlist(limit=limit)

    return _get_cached_selector_result(f"finviz_candidate_shortlist:{int(limit or 0)}", build)


def get_finviz_portfolio_overlay() -> Dict:
    return _get_cached_selector_result(
        "finviz_portfolio_overlay",
        lambda: FinvizPortfolioOverlayService().build_current_portfolio_overlay(),
    )


def get_finviz_opportunity_watchlist() -> Dict:
    return _get_cached_selector_result(
        "finviz_opportunity_watchlist",
        lambda: FinvizOpportunityWatchlistService().build_watchlist(),
    )


def get_riesgo_portafolio_detallado() -> Dict[str, float]:
    return build_riesgo_portafolio_detallado_payload(
        get_activos_invertidos_fn=_get_activos_invertidos,
        get_dashboard_kpis_fn=get_dashboard_kpis,
        build_riesgo_portafolio_detallado_fn=build_riesgo_portafolio_detallado,
    )


def get_analytics_mensual() -> Dict[str, float]:
    return _build_operations_activity()


def get_actividad_reciente(days: int = 30) -> Dict[str, float]:
    """Igual que `get_analytics_mensual`, sobre los ultimos dias en lugar del mes calendario."""
    return _build_operations_activity(days=days)


def _build_operations_activity(days: int | None = None) -> Dict[str, float]:
    return build_analytics_mensual(
        usd_ars_rate=get_usd_ars_rate(get_latest_resumen_data()), usd_symbols=get_usd_symbols(), days=days
    )


def get_portafolio_clasificado_fecha(portafolio_fecha) -> Dict[str, List[Dict]]:
    """Clasifica un portafolio historico en categorias (version simplificada para evolucion historica)."""
    return build_portafolio_clasificado_fecha(portafolio_fecha)


# Todas las fotos guardadas, no solo el ultimo anio.
_DIAS_DE_HISTORIA = 3650


def get_evolucion_historica(days: int = 30, max_points: int = 14) -> Dict[str, list]:
    """Obtiene evolucion historica consolidada por dia calendario."""
    return build_evolucion_historica(days=days, max_points=max_points)


def get_patrimonio_historico() -> Dict:
    """Patrimonio desde la primera operacion, para Resumen. Vacio si los movimientos importados no alcanzan."""
    return _get_cached_selector_result(
        "patrimonio_historico", lambda: get_patrimonio_desde_inicio(build_patrimonio_series(_DIAS_DE_HISTORIA)) or {}
    )


def get_objetivos_rebalanceo() -> Dict[str, Dict[str, float]]:
    """Define objetivos de asignacion por bloque patrimonial y sectorial."""
    return _historical_get_objetivos_rebalanceo(PortfolioParameters.get_active_or_default())


def mapear_sector_a_categoria(sector: str) -> str:
    """Mapea sectores especificos a categorias objetivo."""
    return _historical_mapear_sector_a_categoria(sector)


def get_senales_rebalanceo() -> Dict[str, list]:
    """Genera señales de rebalanceo basadas en objetivos definidos."""
    patrimonial = {clave: float(valor) for clave, valor in get_concentracion_patrimonial().items()}
    if patrimonial:
        patrimonial["Liquidez"] += patrimonial.pop("Cash Management", 0.0)
    params = PortfolioParameters.get_active_or_default()
    return build_senales_rebalanceo(
        concentracion_patrimonial=patrimonial,
        concentracion_sectorial=get_concentracion_sectorial(),
        latest_portafolio_data=get_latest_portafolio_data(),
        objetivos=get_objetivos_rebalanceo(),
        umbral_posicion_alta=float(params.max_single_position),
        tolerancia=float(params.rebalance_threshold),
    )


def get_objetivos_patrimonio() -> List[Dict]:
    """Patrimonio de hoy contra los objetivos. Lo muestra Estrategia y decide el reparto del aporte mensual."""
    kpis = get_dashboard_kpis()
    params = PortfolioParameters.get_active_or_default()
    return build_objetivos(
        distribucion_pais=get_distribucion_pais(base="portafolio_invertido"),
        liquidez=float(kpis.get("liquidez_total_combinada") or 0),
        titulos_eeuu=float(kpis.get("titulos_eeuu") or 0),
        targets=params.get_target_weights_dict(),
        tolerancia=float(params.rebalance_threshold),
    )


def get_objetivos_tras_aporte(*, verdict: Dict, aporte: float) -> List[Dict]:
    """Objetivos de Planeación si se sigue lo que dice la pagina. Sin compra, todo el aporte queda en liquidez."""
    kpis = get_dashboard_kpis()
    params = PortfolioParameters.get_active_or_default()
    compras = verdict["purchase_plan"] if verdict.get("key") == "buy" else []
    return build_objetivos_tras_aporte(
        compras=compras,
        aporte=float(aporte),
        paises=dict(
            ParametroActivo.objects.filter(simbolo__in=[compra["symbol"] for compra in compras])
            .exclude(pais_exposicion="")
            .values_list("simbolo", "pais_exposicion")
        ),
        distribucion_pais=get_distribucion_pais(base="portafolio_invertido"),
        liquidez=float(kpis.get("liquidez_total_combinada") or 0),
        titulos_eeuu=float(kpis.get("titulos_eeuu") or 0),
        targets=params.get_target_weights_dict(),
        tolerancia=float(params.rebalance_threshold),
    )


def get_estrategia_summary() -> Dict:
    """Composicion del patrimonio y desvios contra los objetivos de Planeación."""
    kpis = get_dashboard_kpis()
    params = PortfolioParameters.get_active_or_default()
    liquidez = float(kpis.get("liquidez_total_combinada") or 0)
    titulos_eeuu = float(kpis.get("titulos_eeuu") or 0)
    senales = get_senales_rebalanceo()
    fragility_score = get_analytics_v2_dashboard_summary()["stress_testing"]["fragility_score"]
    distribucion_sector = get_distribucion_sector(base="portafolio_invertido")
    return {
        "composicion": build_composicion(
            distribucion_sector=distribucion_sector,
            distribucion_pais=get_distribucion_pais(base="portafolio_invertido"),
            distribucion_tipo=get_distribucion_tipo_patrimonial(base="portafolio_invertido"),
            liquidez=liquidez,
            titulos_eeuu=titulos_eeuu,
        ),
        "objetivos": get_objetivos_patrimonio(),
        "sectores": build_objetivos_sector(
            distribucion_sector=distribucion_sector,
            targets=params.get_sector_targets_dict(),
            tolerancia=float(params.rebalance_threshold),
        ),
        "posiciones": senales["posiciones_mayor_peso"],
        "tolerancia": float(params.rebalance_threshold),
        "max_posicion": float(params.max_single_position),
        "sin_clasificar": senales["activos_sin_metadata"],
        "fragilidad_nivel": get_fragility_level(fragility_score),
        "liquidez_objetivo": float(params.liquidez_target),
    }


def get_active_alerts() -> list:
    """Evalua las reglas sobre los datos actuales, sin depender de la tarea periodica de Celery."""
    # Import local: el motor de alertas importa selectors de este modulo.
    from apps.core.services.alerts_engine import AlertsEngine

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    tipo_labels = dict(Alert.ALERT_TYPES)
    alerts = [
        {**alert, "tipo_label": tipo_labels.get(alert["tipo"], alert["tipo"])}
        for alert in AlertsEngine().generate_alerts()
    ]
    return sorted(alerts, key=lambda alert: severity_order.get(alert["severidad"], 3))


# Dias desde los que un dato se considera atrasado. El IPC es mensual y se publica con demora.
PORTFOLIO_STALE_DAYS = 4
MACRO_STALE_DAYS = {
    "usdars_oficial": ("Dólar oficial", 7),
    "usdars_mep": ("Dólar MEP", 7),
    "riesgo_pais_arg": ("Riesgo país", 7),
    "badlar_privada": ("BADLAR", 7),
    "uva": ("UVA", 7),
    "ipc_nacional": ("IPC", 80),
}


MERCADO_STALE_DAYS = BenchmarkSeriesService.STALE_DAYS
MOVIMIENTOS_STALE_DAYS = 31
_USO_MACRO = {
    "usdars_oficial": ("Dólar oficial", "Resumen"),
    "usdars_mep": ("Dólar MEP", "Valor de tus dólares en toda la app"),
    "usdars_ccl": ("Dólar CCL", "Dólar financiero en Resumen"),
    "uva": ("UVA", "Evolución sin inflación"),
    "ipc_nacional": ("IPC", "Inflación en Resumen y Estrategia"),
    "badlar_privada": ("BADLAR", "Comparar con una tasa en pesos"),
    "riesgo_pais_arg": ("Riesgo país", "Resumen y señales de Planeación"),
}


def get_estado_datos() -> Dict:
    """Lee solo la base: abrir la pagina no consulta servicios externos."""
    hoy = timezone.localdate()
    ultima_cartera = ActivoPortafolioSnapshot.objects.aggregate(latest=Max("fecha_extraccion"))["latest"]
    filas = [
        build_fila(
            nombre="Cartera y cuentas",
            uso="Todo el sitio",
            accion="iol",
            hasta=timezone.localtime(ultima_cartera).date() if ultima_cartera else None,
            dias_maximos=PORTFOLIO_STALE_DAYS,
            hoy=hoy,
        )
    ]
    macro = {
        row["series_key"]: row
        for row in MacroSeriesSnapshot.objects.values("series_key").annotate(
            hasta=Max("fecha"), consultado=Max("updated_at")
        )
    }
    for clave, (nombre, uso) in _USO_MACRO.items():
        serie = macro.get(clave, {})
        filas.append(
            build_fila(
                nombre=nombre,
                uso=uso,
                accion="macro",
                hasta=serie.get("hasta"),
                dias_maximos=MACRO_STALE_DAYS.get(clave, ("", 7))[1],
                hoy=hoy,
                consultado=serie.get("consultado"),
            )
        )
    mercado = [row["daily_latest_date"] for row in BenchmarkSeriesService().get_status_summary()]
    filas.append(
        build_fila(
            nombre="Precios del mercado",
            uso="Comparación en Evolución",
            accion="mercado",
            hasta=min(mercado) if mercado and all(mercado) else None,
            dias_maximos=MERCADO_STALE_DAYS,
            hoy=hoy,
        )
    )
    precios = IOLHistoricalPriceService().get_estado_precios()
    sin_precios = sorted(item["posicion"]["simbolo"] for item in precios if not item["suficientes"])
    con_precios = [item for item in precios if item["hasta"]]
    mas_viejo = min(con_precios, key=lambda item: item["hasta"]) if con_precios else {}
    filas.append(
        build_fila(
            nombre="Precios de tus activos",
            uso="Riesgo por activo" + (f". Faltan precios: {', '.join(sin_precios)}" if con_precios and sin_precios else ""),
            accion="precios",
            hasta=mas_viejo.get("hasta"),
            dias_maximos=MERCADO_STALE_DAYS,
            hoy=hoy,
            consultado=mas_viejo.get("consultado"),
        )
    )
    cobertura = get_cobertura()
    filas.append(
        build_fila(
            nombre="Aportes y retiros",
            uso="Rendimiento en Evolución",
            accion="importar",
            hasta=cobertura[1] if cobertura else None,
            dias_maximos=MOVIMIENTOS_STALE_DAYS,
            hoy=hoy,
        )
    )
    ultima = get_ultima_actualizacion_automatica()
    patrimonio = build_patrimonio_series(365)
    integridad = SnapshotIntegrityService().run_checks(days=120)
    return build_estado_datos(
        filas=filas,
        dias_guardados=len(patrimonio),
        ultima_automatica={"fecha": ultima.created_at, "ok": ultima.status == "success"} if ultima else None,
        fotos_inconsistentes=[item["fecha"] for item in integridad["valuation_inconsistencies"]],
    )


def get_data_freshness(macro_local: Dict) -> Dict:
    """Fecha de los datos de cartera y series macro atrasadas."""
    today = timezone.localdate()
    portfolio_at = (
        ActivoPortafolioSnapshot.objects.order_by("-fecha_extraccion").values_list("fecha_extraccion", flat=True).first()
    )
    portfolio_age = (today - timezone.localtime(portfolio_at).date()).days if portfolio_at else None
    stale_series = []
    for key, (label, max_days) in MACRO_STALE_DAYS.items():
        fecha = macro_local.get(f"{key}_date")
        if fecha and (today - fecha).days > max_days:
            stale_series.append({"label": label, "fecha": fecha})
    return {
        "portfolio_at": portfolio_at,
        "portfolio_age_days": portfolio_age,
        "portfolio_is_stale": portfolio_age is not None and portfolio_age >= PORTFOLIO_STALE_DAYS,
        "macro_stale_series": stale_series,
    }


def get_exposicion_resto() -> Dict:
    """Parte de lo invertido fuera de USA y Argentina, con su detalle por pais o region."""
    inversion = get_portafolio_enriquecido_actual()["inversion"]
    total = sum(item["activo"].valorizado for item in inversion)
    if not total:
        return {"pct": 0.0, "detalle": []}
    por_pais: Dict[str, Decimal] = {}
    for item in inversion:
        pais = item["pais_exposicion"]
        if pais in ("USA", "Estados Unidos", "Argentina"):
            continue
        label = {"N/A": "Sin clasificar", "EM": "Emergentes"}.get(pais, pais)
        por_pais[label] = por_pais.get(label, 0) + item["activo"].valorizado
    detalle = [
        {"pais": pais, "pct": float(valor / total * 100)}
        for pais, valor in sorted(por_pais.items(), key=lambda row: row[1], reverse=True)
    ]
    return {"pct": sum(row["pct"] for row in detalle), "detalle": detalle}


def get_unclassified_positions_summary() -> Dict:
    """Posiciones invertidas sin ParametroActivo: no suman a exposicion por pais ni sector."""
    inversion = get_portafolio_enriquecido_actual()["inversion"]
    unclassified = [item["activo"] for item in inversion if item["sector"] == "N/A"]
    total = sum(item["activo"].valorizado for item in inversion)
    value = sum(activo.valorizado for activo in unclassified)
    return {
        "symbols": [activo.simbolo for activo in unclassified],
        "pct_invertido": float(value / total * 100) if total else 0.0,
    }





def _get_active_risk_contribution_result() -> Dict:
    def build():
        base_service = RiskContributionService()
        covariance_service = CovarianceAwareRiskContributionService(base_service=base_service)
        return resolve_active_risk_contribution_result(
            base_risk_service=base_service,
            covariance_risk_service=covariance_service,
        )

    return _get_cached_selector_result("analytics_v2_active_risk_contribution", build)


def get_risk_contribution_detail() -> Dict:
    """Construye el detalle server-rendered de contribucion al riesgo."""

    def build():
        return build_risk_contribution_detail(
            resolved=_get_active_risk_contribution_result(),
            explanation_service=AnalyticsExplanationService(),
        )

    return _get_cached_selector_result("analytics_v2_risk_contribution_detail", build)


def get_scenario_analysis_detail() -> Dict:
    """Construye el detalle server-rendered de escenarios."""

    def build():
        return build_scenario_analysis_detail(
            scenario_service=ScenarioAnalysisService(),
            catalog_service=ScenarioCatalogService(),
        )

    return _get_cached_selector_result("analytics_v2_scenario_analysis_detail", build)


def get_factor_exposure_detail() -> Dict:
    """Construye el detalle server-rendered de exposicion factorial."""

    def build():
        return build_factor_exposure_detail(
            factor_result=FactorExposureService().calculate(),
            explanation_service=AnalyticsExplanationService(),
        )

    return _get_cached_selector_result("analytics_v2_factor_exposure_detail", build)


def get_stress_fragility_detail() -> Dict:
    """Construye el detalle server-rendered de stress testing."""

    def build():
        catalog_service = StressCatalogService()
        stress_service = StressFragilityService()
        stress_rows = []
        for stress in catalog_service.list_stresses():
            result = stress_service.calculate(stress["stress_key"])
            stress_rows.append(
                {
                    "stress_key": stress.get("stress_key"),
                    "scenario_key": result.get("scenario_key") or stress.get("stress_key"),
                    "label": stress.get("label"),
                    "description": stress.get("description"),
                    "category": stress.get("category"),
                    "fragility_score": result.get("fragility_score"),
                    "total_loss_pct": float(result.get("total_loss_pct") or 0.0),
                    "total_loss_money": float(result.get("total_loss_money") or 0.0),
                    "total_loss_usd_pct": result.get("total_loss_usd_pct"),
                    "total_loss_usd_money": result.get("total_loss_usd_money"),
                    "top_sector": (result.get("vulnerable_sectors") or [{}])[0] if result.get("vulnerable_sectors") else None,
                    "top_country": (result.get("vulnerable_countries") or [{}])[0] if result.get("vulnerable_countries") else None,
                    "vulnerable_assets": result.get("vulnerable_assets", []),
                    "vulnerable_sectors": result.get("vulnerable_sectors", []),
                    "vulnerable_countries": result.get("vulnerable_countries", []),
                    "metadata": result.get("metadata", {}),
                }
            )
        return build_stress_fragility_detail(
            stress_rows=stress_rows,
            explanation_service=AnalyticsExplanationService(),
        )

    return _get_cached_selector_result("analytics_v2_stress_fragility_detail", build)


def get_expected_return_detail() -> Dict:
    """Construye el detalle server-rendered de retorno esperado."""

    def build():
        return build_expected_return_detail(
            result=ExpectedReturnService().calculate(),
            explanation_service=AnalyticsExplanationService(),
        )

    return _get_cached_selector_result("analytics_v2_expected_return_detail", build)


def get_riesgo_page() -> Dict:
    """Reune los detalles de riesgo en los datos de una sola pagina."""
    return build_riesgo_page(
        escenarios=get_scenario_analysis_detail(),
        crisis=get_stress_fragility_detail(),
        riesgo=get_risk_contribution_detail(),
        estilos=get_factor_exposure_detail(),
        retorno=get_expected_return_detail(),
    )


def get_evolucion_page(days: int = 365) -> Dict:
    """Cambio del patrimonio en el ultimo anio, para Evolucion."""

    def build():
        desde = timezone.now().date() - timedelta(days=days + 7)
        patrimonio = build_patrimonio_series(days)
        tiene_datos = len(patrimonio) >= 2
        dolar = get_dolar(
            patrimonio.index[0].date() if tiene_datos else desde,
            patrimonio.index[-1].date() if tiene_datos else timezone.localdate(),
        )
        page = build_evolucion_page(
            patrimonio=patrimonio,
            flujos=get_flujos(patrimonio.index[0].date(), patrimonio.index[-1].date()) if tiene_datos else [],
            cobertura=get_cobertura(),
            uva=_get_macro_series("uva", desde),
            dolar=dolar["serie"],
            dolar_nombre=dolar["nombre"],
        )
        page["ganancias"] = build_ganancias_periodos(page, get_ganancias, get_intereses_caucion)
        page["ganancias_inicio"] = build_ganancias_desde_inicio(page, get_ganancias_desde_inicio, get_intereses_caucion)
        # Con los movimientos desde el principio se puede repartir esa misma ganancia entre los meses.
        meses = get_ganancias_mensuales(page["total"]["hasta"]) if page["ganancias_inicio"] else None
        page["ganancias_por_mes"] = build_ganancias_por_mes(meses)
        page["riesgo"] = _get_riesgo_mensual(meses, page["total"]) if tiene_datos else {"falta": "movimientos"}
        return page

    return _get_cached_selector_result(f"evolucion_page:{days}", build)


def _get_riesgo_mensual(meses: List[Dict] | None, total: Dict) -> Dict:
    hasta = total["hasta"]
    # Los 12 meses completos anteriores y el que esta en curso, con unos dias de margen para el dolar.
    desde = (pd.Timestamp(hasta) - pd.DateOffset(months=MESES_RIESGO + 1)).date() - timedelta(days=7)
    simbolo = ParametrosBenchmark.LOCAL_STOCK_REFERENCE
    spy = get_precios_historicos({simbolo}, desde).get(simbolo)
    return build_riesgo_mensual(
        meses=meses,
        final=total["final"],
        flujos=get_flujos(desde, hasta),
        dolar=get_dolar(desde, hasta)["serie"],
        badlar=_get_macro_series("badlar_privada", desde),
        uva=_get_macro_series("uva", desde),
        # El CEDEAR y no SPY por el MEP: es lo que se puede comprar, y sigue a otro dolar (D-034).
        spy=sin_cambios_de_ratio(spy) if spy is not None else pd.Series(dtype=float, index=pd.DatetimeIndex([])),
        dividendos=BenchmarkSeriesService().get_dividend_levels("cedear_usa", desde),
    )


def _get_macro_series(series_key: str, desde) -> pd.Series:
    rows = MacroSeriesSnapshot.objects.filter(series_key=series_key, fecha__gte=desde).order_by("fecha")
    values = dict(rows.values_list("fecha", "value"))
    return pd.Series(list(values.values()), index=pd.to_datetime(list(values)), dtype=float)


def get_posiciones_simulables() -> List[Dict]:
    return build_posiciones_simulables(_get_activos_invertidos())


def simular_operacion_actual(*, operacion: str, simbolo: str, importe: float) -> Dict:
    """Prueba una compra o venta sobre la cartera de hoy. No guarda ni envia nada."""
    kpis = get_dashboard_kpis()
    params = PortfolioParameters.get_active_or_default()
    return simular_operacion(
        posicion=next(item for item in get_posiciones_simulables() if item["simbolo"] == simbolo),
        operacion=operacion,
        importe=importe,
        distribucion_pais=get_distribucion_pais(base="portafolio_invertido"),
        liquidez=float(kpis.get("liquidez_total_combinada") or 0),
        titulos_eeuu=float(kpis.get("titulos_eeuu") or 0),
        targets=params.get_target_weights_dict(),
        tolerancia=float(params.rebalance_threshold),
        max_posicion=float(params.max_single_position),
    )


def get_cartera_rows() -> List[Dict]:
    """Todo el patrimonio en filas, para Cartera detallada."""
    cobertura = get_cobertura()
    return build_cartera_rows(
        portafolio=get_portafolio_enriquecido_actual(),
        kpis=get_dashboard_kpis(),
        cobros=get_cobros(*cobertura) if cobertura else None,
        cobros_desde=cobertura[0] if cobertura else None,
    )


def get_analytics_v2_dashboard_summary() -> Dict:
    """Resume Analytics v2 para consumo server-rendered en dashboard."""

    def build():
        resolved_risk = _get_active_risk_contribution_result()
        return build_analytics_v2_dashboard_summary(
            resolved_risk=resolved_risk,
            base_risk_service=RiskContributionService(),
            scenario_service=ScenarioAnalysisService(),
            factor_service=FactorExposureService(),
            explanation_service=AnalyticsExplanationService(),
            stress_service=StressFragilityService(),
            expected_return_service=ExpectedReturnService(),
            local_macro_service=LocalMacroSignalsService(),
            scenario_catalog_service=ScenarioCatalogService(),
            stress_catalog_service=StressCatalogService(),
        )

    return _get_cached_selector_result("analytics_v2_dashboard_summary", build)

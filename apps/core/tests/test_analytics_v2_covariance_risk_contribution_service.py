from datetime import timedelta

import numpy as np
import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.core.services.analytics_v2.covariance_risk_contribution_service import (
    CovarianceAwareRiskContributionService,
)
from apps.core.services.analytics_v2.risk_contribution_service import RiskContributionService
from apps.core.tests.retornos_sinteticos import build_retornos
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


def _make_asset_snapshot(fecha, simbolo, valorizado, *, tipo="ACCIONES", moneda="peso_Argentino"):
    return ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=fecha,
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=f"Activo {simbolo}",
        cantidad=10,
        comprometido=0,
        disponible_inmediato=10,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=100,
        ppc=90,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=valorizado,
        pais_titulo="Argentina",
        mercado="BCBA",
        tipo=tipo,
        moneda=moneda,
    )


def _seed_position(
    now,
    symbol,
    sector,
    country,
    patrimonial,
    *,
    value,
    strategic_bucket="Growth",
    tipo="ACCIONES",
):
    ParametroActivo.objects.create(
        simbolo=symbol,
        sector=sector,
        bloque_estrategico=strategic_bucket,
        pais_exposicion=country,
        tipo_patrimonial=patrimonial,
    )
    _make_asset_snapshot(now, symbol, value, tipo=tipo, moneda="dolar_Estadounidense")


def _patch_returns(monkeypatch, returns):
    monkeypatch.setattr(
        RiskContributionService, "_load_returns", lambda self, symbols, *, lookback_days: returns
    )


def _seed_three_positions():
    now = timezone.now()
    _seed_position(now, "AAPL", "Tecnologia", "USA", "Equity", value=1000)
    _seed_position(now, "SPY", "Indice", "USA", "Equity", value=900, strategic_bucket="Core", tipo="CEDEARS")
    _seed_position(now, "GD30", "Soberano", "Argentina", "Bond", value=800, strategic_bucket="Argentina", tipo="TitulosPublicos")
    return now


COVARIANCE = np.array([[0.09, 0.03, 0.01], [0.03, 0.04, 0.01], [0.01, 0.01, 0.02]])
SYMBOLS = ["AAPL", "SPY", "GD30"]


@pytest.mark.django_db
def test_falls_back_when_few_assets_have_prices():
    _seed_three_positions()

    result = CovarianceAwareRiskContributionService().calculate()

    assert result["model_variant"] == "mvp_proxy"
    assert result["portfolio_volatility_proxy"] is None
    assert result["covariance_observations"] == 0
    assert "insufficient_covariance_history" in result["metadata"]["warnings"]


@pytest.mark.django_db
def test_joint_risk_matches_the_covariance_of_the_prices(monkeypatch):
    _seed_three_positions()
    _patch_returns(monkeypatch, build_retornos(SYMBOLS, COVARIANCE))

    result = CovarianceAwareRiskContributionService().calculate(top_n=3)

    weights = np.array([1000, 900, 800]) / 2700
    assert result["model_variant"] == "covariance_aware"
    assert result["covariance_observations"] == 120
    assert result["portfolio_volatility_proxy"] == pytest.approx(100 * (weights @ COVARIANCE @ weights) ** 0.5, abs=0.01)
    assert result["undiversified_volatility"] == pytest.approx(100 * weights @ np.sqrt(np.diag(COVARIANCE)), abs=0.01)
    assert [item["volatility_proxy"] for item in result["items"]] == pytest.approx([30.0, 20.0, 14.14], abs=0.01)
    assert sum(item["contribution_pct"] for item in result["items"]) == pytest.approx(100.0, abs=0.02)
    assert len(result["top_contributors"]) == 3
    assert result["metadata"]["confidence"] == "high"


@pytest.mark.django_db
def test_assets_without_prices_stay_with_an_estimated_volatility(monkeypatch):
    now = _seed_three_positions()
    _seed_position(now, "FONDO", "Liquidez", "Argentina", "FCI", value=300, tipo="FondoComundeInversion")
    _patch_returns(monkeypatch, build_retornos(SYMBOLS, COVARIANCE))

    result = CovarianceAwareRiskContributionService().calculate()

    items = {item["symbol"]: item for item in result["items"]}
    assert result["model_variant"] == "covariance_aware"
    assert result["excluded_symbols"] == ["FONDO"]
    assert items["FONDO"]["used_volatility_fallback"] is True
    assert items["FONDO"]["volatility_proxy"] == 5.0
    assert items["FONDO"]["contribution_pct"] > 0
    assert items["AAPL"]["used_volatility_fallback"] is False
    assert sum(item["weight_pct"] for item in result["items"]) == pytest.approx(100.0, abs=0.02)
    assert result["metadata"]["confidence"] == "medium"


@pytest.mark.django_db
def test_falls_back_when_coverage_is_too_low(monkeypatch):
    now = _seed_three_positions()
    _seed_position(now, "MELI", "Tecnologia / E-commerce", "Latam", "Equity", value=1500)
    _patch_returns(monkeypatch, build_retornos(SYMBOLS, COVARIANCE))

    result = CovarianceAwareRiskContributionService().calculate()

    assert result["model_variant"] == "mvp_proxy"
    assert "insufficient_covariance_coverage" in result["metadata"]["warnings"]
    assert "MELI" in result["excluded_symbols"]


def test_correlation_fills_missing_pairs_and_stays_valid():
    returns = build_retornos(["A", "B", "C"], [[0.04, 0.03, 0.0], [0.03, 0.04, 0.0], [0.0, 0.0, 0.04]])
    # A y C no comparten ruedas suficientes.
    returns.loc[returns.index[:60], "A"] = np.nan
    returns.loc[returns.index[60:], "C"] = np.nan

    matrix = CovarianceAwareRiskContributionService._build_correlation(returns, ["A", "B", "C", "SIN_PRECIOS"])

    assert matrix.shape == (4, 4)
    assert np.isfinite(matrix).all()
    assert np.allclose(np.diag(matrix), 1.0)
    assert np.linalg.eigvalsh(matrix).min() > -1e-9


@pytest.mark.django_db
def test_covariance_aware_risk_contribution_builds_signals_from_advanced_result(monkeypatch):
    now = timezone.now()

    fixtures = [
        ("AAPL", "Tecnologia", "USA", "Equity", 1000),
        ("MSFT", "Tecnologia", "USA", "Equity", 1000),
        ("BOND", "Soberano", "Argentina", "Bond", 1000),
    ]

    for symbol, sector, country, patrimonial, _ in fixtures:
        ParametroActivo.objects.create(
            simbolo=symbol,
            sector=sector,
            bloque_estrategico="Test",
            pais_exposicion=country,
            tipo_patrimonial=patrimonial,
        )

    for symbol, _, _, _, value in fixtures:
        _make_asset_snapshot(
            now,
            symbol,
            value,
            tipo="ACCIONES" if symbol != "BOND" else "TitulosPublicos",
            moneda="dolar_Estadounidense" if symbol != "BOND" else "peso_Argentino",
        )

    symbols = ["AAPL", "MSFT", "BOND"]
    _patch_returns(monkeypatch, build_retornos(symbols, [[0.09, 0.08, 0.0], [0.08, 0.09, 0.0], [0.0, 0.0, 0.02]]))

    service = CovarianceAwareRiskContributionService()
    signals = service.build_recommendation_signals(top_n=3)
    keyed = {signal["signal_key"]: signal for signal in signals}

    assert "risk_concentration_top_assets" in keyed
    assert keyed["risk_concentration_top_assets"]["evidence"]["symbols"][:2] == ["AAPL", "MSFT"]
    assert "risk_concentration_tech" in keyed


@pytest.mark.django_db
def test_covariance_aware_risk_contribution_reuses_mvp_signal_logic_when_falling_back():
    now = timezone.now()

    tech_assets = [
        ("AAPL", [1000, 1120, 1040, 1180, 1210]),
        ("MSFT", [900, 1005, 940, 1060, 1090]),
        ("NVDA", [800, 930, 860, 1020, 1080]),
    ]

    for symbol, _ in tech_assets:
        ParametroActivo.objects.create(
            simbolo=symbol,
            sector="Tecnologia",
            bloque_estrategico="Growth",
            pais_exposicion="USA",
            tipo_patrimonial="Equity",
        )

    for i in range(5):
        fecha = now - timedelta(days=4 - i)
        for symbol, values in tech_assets:
            _make_asset_snapshot(fecha, symbol, values[i], tipo="ACCIONES", moneda="dolar_Estadounidense")

    base_signals = RiskContributionService().build_recommendation_signals(top_n=3)
    advanced_signals = CovarianceAwareRiskContributionService().build_recommendation_signals(top_n=3)

    assert {signal["signal_key"] for signal in advanced_signals} == {signal["signal_key"] for signal in base_signals}


@pytest.mark.django_db
def test_covariance_aware_risk_contribution_records_model_variant_in_observability():
    cache.clear()
    _seed_three_positions()

    CovarianceAwareRiskContributionService().calculate()

    from apps.core.services.observability import get_state_summary

    summary = get_state_summary("analytics_v2.risk_contribution.model_variant")
    assert summary["count"] == 1
    assert summary["latest_state"] == "mvp_proxy"
    assert summary["latest_extra"]["reason"] == "insufficient_covariance_history"

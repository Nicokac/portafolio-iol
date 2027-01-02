from types import SimpleNamespace

import pandas as pd
import pytest

from apps.core.services.analytics_v2.fund_mix import FUND_MIXES
from apps.core.services.analytics_v2.risk_contribution_service import RiskContributionService
from apps.core.services.analytics_v2.scenario_sensitivity_service import ScenarioSensitivityService
from apps.core.services.analytics_v2.schemas import NormalizedPosition


def _fund(symbol, currency="ARS"):
    return NormalizedPosition(
        symbol=symbol, description=symbol, market_value=1000.0, weight_pct=5.0, sector="FCI", country="Argentina",
        asset_type="fci", strategic_bucket="Argentina", patrimonial_type="FCI", currency=currency,
        instrument_type="FondoComundeInversion",
    )  # fmt: skip


@pytest.mark.parametrize("symbol", FUND_MIXES)
def test_parts_add_up_to_the_whole_fund(symbol):
    assert sum(part.weight for part in FUND_MIXES[symbol].parts) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("symbol", "currency", "scenario", "expected"),
    [
        # Cada parte del fondo reacciona como si se hubiera comprado suelta.
        ("IOLPORA", "ARS", "spy_down_20", 0.27 * -0.20 + 0.05 * -0.12 + 0.28 * -0.12 + 0.30 * -0.04),
        ("IOLPORA", "ARS", "tech_shock", 0.27 * -0.18),
        ("IOLPORA", "ARS", "argentina_stress", 0.28 * -0.25 + 0.30 * -0.30),
        ("IOLPORA", "ARS", "ars_devaluation", (0.32 + 0.15) * 0.20 + (0.28 + 0.15) * -0.08),
        # Bonos cortos: un tercio de lo que cae uno largo, pero suben con el dolar lo mismo.
        ("IOLDOLD", "USD", "argentina_stress", -0.10),
        ("IOLDOLD", "USD", "em_stress", -0.04),
        ("IOLDOLD", "USD", "ars_devaluation", 0.20),
        # Sin ficha vale lo que dice el tipo de fondo.
        ("OTRO", "ARS", "argentina_stress", -0.25),
        ("OTRO", "USD", "argentina_stress", 0.0),
    ],
)
def test_crisis_follow_what_the_fund_holds(symbol, currency, scenario, expected):
    result = ScenarioSensitivityService().resolve_asset_sensitivity(scenario, _fund(symbol, currency))

    assert result["shock_multiplier"] == pytest.approx(expected, abs=0.0001)


@pytest.mark.parametrize(("symbol", "expected"), [("IOLPORA", 0.11), ("IOLDOLD", 0.05), ("OTRO", 0.05)])
def test_volatility_of_the_fact_sheet_is_used_until_there_is_history(symbol, expected):
    service = RiskContributionService()
    position = SimpleNamespace(simbolo=symbol, tipo="FondoComundeInversion")

    assumed = service._resolve_volatility_proxy(position, None, pd.DataFrame())
    assert (assumed.value, assumed.used_fallback) == (expected, True)

    measured = service._resolve_volatility_proxy(position, None, pd.DataFrame({symbol: [0.01, -0.01, 0.01]}))
    assert not measured.used_fallback

from apps.core.services.analytics_v2.schemas import NormalizedPosition
from apps.core.services.candidate_asset_ranking_service import CandidateAssetRankingService


class DummyFactorExposureService:
    def __init__(self, result):
        self.result = result

    def calculate(self):
        return self.result


class DummyStressFragilityService:
    def __init__(self, result):
        self.result = result

    def get_worst_crisis(self):
        return self.result


def make_crisis(change, assets):
    """`assets`: simbolo -> (valor, variacion en la crisis)."""
    return {
        "label": "Crisis de prueba",
        "change": change,
        "assets": {symbol: {"market_value": value, "change": drop} for symbol, (value, drop) in assets.items()},
    }


class DummyRiskContributionService:
    def __init__(self, result):
        self.result = result

    def calculate(self, lookback_days=90, top_n=5):
        assert top_n == 5
        return self.result


class DummyCovarianceRiskContributionService:
    def __init__(self, result):
        self.result = result

    def calculate(self, lookback_days=252, top_n=5):
        assert top_n == 5
        return self.result


def make_position(
    symbol,
    *,
    market_value,
    weight_pct,
    sector,
    country,
    asset_type,
    strategic_bucket="",
    patrimonial_type="",
    currency="USD",
):
    return NormalizedPosition(
        symbol=symbol,
        description=f"Activo {symbol}",
        market_value=market_value,
        weight_pct=weight_pct,
        sector=sector,
        country=country,
        asset_type=asset_type,
        strategic_bucket=strategic_bucket,
        patrimonial_type=patrimonial_type,
        currency=currency,
    )


def build_service(
    *,
    monthly_plan=None,
    positions=None,
    factor_result=None,
    worst_crisis=None,
    risk_result=None,
    covariance_result=None,
):
    return CandidateAssetRankingService(
        monthly_allocation_loader=lambda capital_amount: monthly_plan
        or {
            "capital_total": int(capital_amount),
            "recommended_blocks": [
                {"bucket": "defensive", "label": "Defensivo / resiliente", "score": 4.8},
                {"bucket": "global_index", "label": "Índice global", "score": 3.6},
            ],
            "avoided_blocks": [{"bucket": "tech_growth", "label": "Tecnología / crecimiento"}],
        },
        positions_loader=lambda: positions
        if positions is not None
        else [
            make_position(
                "KO",
                market_value=1200,
                weight_pct=6.0,
                sector="Consumo defensivo",
                country="USA",
                asset_type="equity",
                strategic_bucket="Dividend",
                patrimonial_type="Dividend",
            ),
            make_position(
                "PEP",
                market_value=1100,
                weight_pct=5.5,
                sector="Consumo defensivo",
                country="USA",
                asset_type="equity",
                strategic_bucket="Defensive",
                patrimonial_type="Dividend",
            ),
            make_position(
                "SPY",
                market_value=3000,
                weight_pct=12.0,
                sector="Indice",
                country="USA",
                asset_type="equity",
                strategic_bucket="Index",
                patrimonial_type="Growth",
            ),
            make_position(
                "AAPL",
                market_value=2800,
                weight_pct=11.0,
                sector="Tecnologia",
                country="USA",
                asset_type="equity",
                strategic_bucket="Growth",
                patrimonial_type="Growth",
            ),
        ],
        factor_exposure_service=DummyFactorExposureService(
            factor_result
            or {
                "underrepresented_factors": ["defensive", "dividend"],
                "dominant_factor": "growth",
                "metadata": {"warnings": []},
            }
        ),
        stress_fragility_service=DummyStressFragilityService(worst_crisis),
        risk_contribution_service=DummyRiskContributionService(
            risk_result
            or {
                "items": [
                    {"symbol": "KO", "contribution_pct": 4.2},
                    {"symbol": "PEP", "contribution_pct": 5.1},
                    {"symbol": "SPY", "contribution_pct": 9.0},
                    {"symbol": "AAPL", "contribution_pct": 21.0},
                ]
            }
        ),
        covariance_risk_contribution_service=DummyCovarianceRiskContributionService(
            covariance_result or {"model_variant": "mvp_proxy"}
        ),
    )


def test_build_ranking_returns_ranked_candidates_by_block():
    service = build_service()

    result = service.build_ranking(600000)

    assert result["capital_total"] == 600000
    assert result["candidate_assets_count"] >= 2
    assert result["candidate_assets"]
    assert result["candidate_assets"][0]["block"] == "defensive"
    assert result["candidate_assets"][0]["rank"] == 1
    assert result["candidate_assets"][0]["asset"] in {"KO", "PEP"}
    assert "defensive_sector_match" in result["candidate_assets"][0]["reasons"]
    assert [item["score"] for item in result["by_block"][0]["candidates"]] == sorted(
        [item["score"] for item in result["by_block"][0]["candidates"]],
        reverse=True,
    )
    assert "«Defensivo / resiliente», «Índice global»" in result["explanation"]


def test_build_ranking_penalizes_high_risk_assets():
    service = build_service()

    result = service.build_ranking(600000)

    assets = {item["asset"]: item for item in result["candidate_assets"]}
    assert "AAPL" not in assets
    assert assets["KO"]["score"] > assets["SPY"]["score"]


def test_build_ranking_handles_single_asset_portfolio():
    service = build_service(
        monthly_plan={
            "capital_total": 600000,
            "recommended_blocks": [{"bucket": "defensive", "label": "Defensivo / resiliente", "score": 4.8}],
            "avoided_blocks": [],
        },
        positions=[
            make_position(
                "KO",
                market_value=1200,
                weight_pct=6.0,
                sector="Consumo defensivo",
                country="USA",
                asset_type="equity",
                strategic_bucket="Dividend",
                patrimonial_type="Dividend",
            )
        ],
    )

    result = service.build_ranking(600000)

    assert result["candidate_assets_count"] == 1
    assert result["candidate_assets"][0]["asset"] == "KO"
    assert result["candidate_assets"][0]["rank"] == 1


def test_build_ranking_returns_empty_when_no_positions_exist():
    service = build_service(positions=[])

    result = service.build_ranking(600000)

    assert result["candidate_assets_count"] == 0
    assert result["candidate_assets"] == []
    assert "No hay activos elegibles" in result["explanation"]


def test_build_ranking_returns_empty_when_all_candidates_are_penalized():
    service = build_service(
        monthly_plan={
            "capital_total": 600000,
            "recommended_blocks": [{"bucket": "defensive", "label": "Defensivo / resiliente", "score": 4.8}],
            "avoided_blocks": [
                {"bucket": "tech_growth"},
                {"bucket": "argentina_local"},
                {"bucket": "local_crisis"},
            ],
        },
        positions=[
            make_position(
                "TXAR",
                market_value=1800,
                weight_pct=9.0,
                sector="Tecnologia",
                country="Argentina",
                asset_type="equity",
                strategic_bucket="Growth",
                patrimonial_type="Growth",
            )
        ],
        factor_result={"underrepresented_factors": [], "dominant_factor": "growth", "metadata": {"warnings": []}},
        worst_crisis=make_crisis(-0.10, {"TXAR": (1800, -0.30)}),
        risk_result={"items": [{"symbol": "TXAR", "contribution_pct": 28.0}]},
    )

    result = service.build_ranking(600000)

    assert result["candidate_assets_count"] == 0
    assert result["candidate_assets"] == []
    assert result["by_block"][0]["candidates"] == []


def _defensive(symbol, value=1000):
    return make_position(
        symbol, market_value=value, weight_pct=1.0, sector="Consumo defensivo", country="USA", asset_type="equity"
    )


def _rank(volatility, *, values=None, crisis_change=-0.10, drop=-0.20, fallback=()):
    values = values or {}
    service = build_service(
        monthly_plan={"capital_total": 400000, "recommended_blocks": [{"bucket": "defensive", "label": "Defensivo"}]},
        positions=[_defensive(symbol, values.get(symbol, 1000)) for symbol in volatility],
        worst_crisis=make_crisis(crisis_change, {symbol: (values.get(symbol, 1000), drop) for symbol in volatility}),
        risk_result={
            "items": [
                {"symbol": symbol, "volatility_proxy": value, "used_volatility_fallback": symbol in fallback}
                for symbol, value in volatility.items()
            ]
        },
    )
    result = service.build_ranking(400000)
    return result, {item["asset"]: item["crisis_points"] for item in result["candidate_assets"]}


def test_less_volatile_assets_rank_first_within_the_same_kind():
    # Promedio 25: uno cae 16% y otro 24%, contra 20% de la cartera.
    result, points = _rank({"KO": 30.0, "MCD": 20.0}, crisis_change=-0.20)

    assert [item["asset"] for item in result["candidate_assets"]] == ["MCD", "KO"]
    assert points == {"MCD": 0.4, "KO": -0.4}
    assert "worst_crisis_helps" in result["candidate_assets"][0]["reasons"]
    assert "Crisis de prueba" in result["explanation"]


def test_position_size_does_not_change_crisis_points():
    _, points = _rank({"KO": 20.0, "MCD": 20.0}, values={"KO": 90000, "MCD": 100})

    assert points["KO"] == points["MCD"] == -2.0


def test_estimated_volatility_keeps_the_scenario_drop():
    _, points = _rank({"KO": 30.0, "MCD": 20.0, "PEP": 90.0}, crisis_change=-0.20, fallback=("PEP",))

    assert points == {"MCD": 0.4, "KO": -0.4, "PEP": 0.0}


def test_without_a_losing_crisis_there_are_no_crisis_points():
    result = build_service(worst_crisis=None).build_ranking(400000)

    assert {item["crisis_points"] for item in result["candidate_assets"]} == {0.0}
    assert "peor crisis" not in result["explanation"]

from apps.dashboard.risk_page import build_riesgo_page


def build(**overrides):
    data = {"escenarios": {}, "crisis": {}, "riesgo": {}, "estilos": {}, "retorno": {}}
    return build_riesgo_page(**{**data, **overrides})


def test_worst_assets_are_sorted_by_loss_and_skip_gains():
    worst = {
        "label": "Crisis",
        "total_impact_pct": -5.0,
        "by_asset": [
            {"symbol": "GRANDE", "estimated_impact_money": 0.0},
            {"symbol": "A", "estimated_impact_money": -10.0},
            {"symbol": "B", "estimated_impact_money": -30.0},
            {"symbol": "C", "estimated_impact_money": 5.0},
        ],
    }
    page = build(escenarios={"scenarios": [], "worst_scenario": worst})

    assert page["peor_escenario"] == "Crisis"
    assert [item["symbol"] for item in page["activos_mas_afectados"]] == ["B", "A"]


def test_scenario_without_losing_sector_has_no_most_affected_sector():
    scenarios = [
        {"label": "Sube", "total_impact_pct": 9.0, "top_sector": {"key": "Salud", "impact_money": 3.0}},
        {"label": "Baja", "total_impact_pct": -9.0, "top_sector": {"key": "Salud", "impact_money": -3.0}},
    ]
    page = build(escenarios={"scenarios": scenarios, "worst_scenario": None})

    assert [row["sector"] for row in page["escenarios"]] == [None, "Salud"]
    assert page["peor_escenario"] is None


def test_codes_are_translated_and_missing_history_is_counted():
    page = build(
        riesgo={"items": [{"used_volatility_fallback": True}, {"used_volatility_fallback": False}]},
        retorno={
            "bucket_rows": [
                {"bucket_key": "equity_beta", "label": "Equity beta", "basis_reference": "static:cedear_usa_usd"},
                {"bucket_key": "liquidity_ars", "basis_reference": "macro:badlar_privada_latest_annual_rate"},
            ]
        },
    )

    assert page["activos_sin_historial"] == 1
    assert [(row["label"], row["origen"]) for row in page["retorno"]["bloques"]] == [
        ("Acciones, CEDEARs y ETF", "Supuesto fijo de la app"),
        ("Caución y fondos comunes", "Tasa BADLAR"),
    ]


def test_assets_are_sorted_by_risk_and_not_by_weight():
    items = [
        {"symbol": "FONDO", "weight_pct": 8.8, "contribution_pct": 1.6},
        {"symbol": "ACCION", "weight_pct": 7.4, "contribution_pct": 9.2},
        {"symbol": "SIN_DATO", "weight_pct": 1.0, "contribution_pct": None},
    ]
    page = build(riesgo={"items": items})

    assert [item["symbol"] for item in page["activos"]] == ["ACCION", "FONDO", "SIN_DATO"]


def test_portfolio_volatility_shows_how_much_diversification_helps():
    page = build(riesgo={"portfolio_volatility_proxy": 18.0, "undiversified_volatility": 27.5})

    assert page["volatilidad"] == {"total": 18.0, "sin_diversificar": 27.5, "ayuda": 9.5}
    assert build(riesgo={"portfolio_volatility_proxy": None})["volatilidad"] is None


def test_empty_details_build_an_empty_page():
    page = build()

    assert page["escenarios"] == page["crisis"] == page["activos"] == page["activos_mas_afectados"] == []


def test_worst_scenario_with_devaluation_measures_losses_in_dollars():
    worst = {
        "label": "Devaluación",
        "total_impact_pct": 5.0,
        "total_impact_usd_pct": -12.5,
        "usd_ars_change": 0.25,
        "by_asset": [
            {"symbol": "CAUCION", "market_value": 100.0, "estimated_impact_pct": 0.0, "estimated_impact_money": 0.0},
            {"symbol": "CEDEAR", "market_value": 100.0, "estimated_impact_pct": 25.0, "estimated_impact_money": 25.0},
        ],
    }
    page = build(escenarios={"scenarios": [worst], "worst_scenario": worst})

    assert page["peor_escenario"] == "Devaluación"
    assert page["peor_escenario_en_dolares"] is True
    assert [(item["symbol"], round(item["estimated_impact_money"], 2)) for item in page["activos_mas_afectados"]] == [("CAUCION", -20.0)]
    assert (page["escenarios"][0]["pct"], page["escenarios"][0]["pct_dolar"]) == (5.0, -12.5)

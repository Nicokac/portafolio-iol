"""Ranking, unidades enteras y actualizacion de datos en Planeacion (D-017)."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.core.cache import cache

from apps.core.services.analytics_v2.schemas import NormalizedPosition
from apps.core.services.candidate_asset_ranking_service import CandidateAssetRankingService
from apps.core.services.incremental_portfolio_simulator import IncrementalPortfolioSimulator
from apps.core.services.market_data.fx_json_client import FXJSONClient
from apps.dashboard.incremental_comparators import (
    _build_split_largest_block_purchase_plan,
    _build_top_candidate_purchase_plan,
)
from apps.dashboard.incremental_simulation import get_preferred_incremental_portfolio_proposal
from apps.dashboard.purchase_units import build_unit_prices, build_whole_unit_plan
from apps.dashboard.selector_cache import _get_cached_selector_result, invalidate_selector_cache


def _position(symbol, *, sector="Índice", country="USA", value=100.0):
    return NormalizedPosition(
        symbol=symbol, description=symbol, market_value=value, weight_pct=1.0, sector=sector, country=country,
        asset_type="equity", strategic_bucket="Core", patrimonial_type="ETF", currency="ARS", gain_pct=0.0, gain_money=0.0,
    )


# --- Ranking ---


@pytest.mark.parametrize(
    ("symbol", "sector", "country", "expected"),
    [
        ("DIA", "Índice", "USA", True),
        ("ACWI", "Indice", "Global", True),
        ("EEM", "Índice", "EM", False),
        ("EWZ", "Índice", "Brasil", False),
        ("BABA", "Tecnología / E-commerce", "China", False),
        ("DISN", "Consumo / Media", "USA", False),
    ],
)
def test_indice_global_solo_incluye_fondos_de_indice(symbol, sector, country, expected):
    position = _position(symbol, sector=sector, country=country)

    assert CandidateAssetRankingService._is_global_index_like(position) is expected


def test_los_empates_se_resuelven_por_efecto_en_la_cartera():
    service = CandidateAssetRankingService(
        monthly_allocation_loader=lambda amount: {
            "capital_total": 400000, "recommended_blocks": [{"bucket": "global_index", "label": "Índice global"}],
        },
        positions_loader=lambda: [_position("DIA", value=10), _position("IEUR", country="Europa", value=50)],
        impact_scorer=lambda symbol, amount: {"DIA": -0.1, "IEUR": 0.05}[symbol],
    )
    service._load_analytics = lambda: {}

    candidates = service.build_ranking(400000)["by_block"][0]["candidates"]

    assert [item["asset"] for item in candidates] == ["IEUR", "DIA"]


def test_la_cartera_de_partida_se_calcula_una_sola_vez():
    runner = Mock(return_value={})
    simulator = IncrementalPortfolioSimulator(
        current_positions_loader=lambda: [_position("DIA"), _position("SPY")], analytics_runner=runner
    )
    for symbol in ("DIA", "SPY"):
        simulator.simulate({"capital_amount": 10, "purchase_plan": [{"symbol": symbol, "amount": 10}]})

    assert runner.call_count == 3


# --- Unidades enteras ---


def test_plan_en_unidades_enteras_reparte_el_sobrante():
    plan = build_whole_unit_plan(
        [
            {"symbol": "MCD", "amount": 166667, "unit_price": 21000},
            {"symbol": "IEUR", "amount": 116667, "unit_price": 11370},
            {"symbol": "O", "amount": 116666, "unit_price": 7915},
        ]
    )

    assert {item["symbol"]: item["units"] for item in plan} == {"MCD": 8, "IEUR": 10, "O": 14}
    leftover = 400000 - sum(item["amount"] for item in plan)
    assert 0 <= leftover < 7915


def test_lo_que_no_alcanza_para_una_unidad_pasa_al_resto_y_los_fondos_no_se_redondean():
    plan = build_whole_unit_plan(
        [
            {"symbol": "AMD", "amount": 50000, "unit_price": 82625},
            {"symbol": "KO", "amount": 50000, "unit_price": 32900},
            {"symbol": "FCI", "amount": 1234.5},
        ]
    )

    assert plan[0]["symbol"] == "KO"
    assert plan[0]["units"] == 3
    assert plan[1] == {"symbol": "FCI", "amount": 1234.5}


def test_precio_por_unidad_contempla_bonos_cada_100_nominales():
    bono = SimpleNamespace(simbolo="GD30", tipo="TitulosPublicos", cantidad=1010, valorizado=925160)
    fondo = SimpleNamespace(simbolo="ADBAICA", tipo="FondoComundeInversion", cantidad=10, valorizado=100)

    assert build_unit_prices([bono, fondo]) == {"GD30": 916.0}


def _ranking(**blocks):
    return {
        "by_block": [
            {"block": bucket, "candidates": [{"asset": asset, "unit_price": price} for asset, price in items]}
            for bucket, items in blocks.items()
        ]
    }


PLAN = {
    "recommended_blocks": [
        {"bucket": "defensive", "label": "Defensivo", "suggested_amount": 100},
        {"bucket": "dividend", "label": "Dividendos", "suggested_amount": 60},
    ]
}


def test_no_repite_un_activo_entre_bloques():
    ranking = _ranking(defensive=[("MCD", 10), ("XLU", 10)], dividend=[("MCD", 10), ("O", 10)])

    assert [item["symbol"] for item in _build_top_candidate_purchase_plan(PLAN, ranking)["purchase_plan"]] == ["MCD", "O"]
    split = _build_split_largest_block_purchase_plan(PLAN, ranking)["purchase_plan"]
    assert [item["symbol"] for item in split] == ["MCD", "XLU", "O"]


def test_si_no_hay_alternativa_repite_el_activo_y_suma_los_montos():
    ranking = _ranking(defensive=[("MCD", 10)], dividend=[("MCD", 10)])

    result = _build_top_candidate_purchase_plan(PLAN, ranking)

    assert result["purchase_plan"] == [{"symbol": "MCD", "amount": 160, "units": 16, "unit_price": 10}]
    assert [item["amount"] for item in result["selected_candidates"]] == [100, 60]


def test_saltea_el_candidato_que_no_se_llega_a_comprar():
    ranking = _ranking(defensive=[("AMD", 500), ("XLU", 10)], dividend=[("O", 10)])

    plan = _build_top_candidate_purchase_plan(PLAN, ranking)["purchase_plan"]

    assert [item["symbol"] for item in plan] == ["XLU", "O"]


def _comparison(key, score, **extra):
    return {"best_proposal_key": key, "proposals": [{"proposal_key": key, "label": key, "comparison_score": score}], **extra}


@pytest.mark.parametrize(("block_amount", "expected"), [(160000, "completa"), (400000, "bloque")])
def test_una_propuesta_parcial_no_le_gana_a_la_que_usa_todo_el_aporte(block_amount, expected):
    module = "apps.dashboard.incremental_simulation"
    with (
        patch(f"{module}.get_incremental_portfolio_simulation_comparison", return_value=_comparison("completa", 0.1)),
        patch(
            f"{module}.get_candidate_incremental_portfolio_comparison",
            return_value=_comparison("bloque", 0.9, block_amount=block_amount),
        ),
        patch(f"{module}.get_candidate_split_incremental_portfolio_comparison", return_value={}),
        patch(f"{module}.get_manual_incremental_portfolio_simulation_comparison", return_value={}),
    ):
        result = get_preferred_incremental_portfolio_proposal({}, capital_amount=400000)

    assert result["preferred"]["proposal_key"] == expected


# --- Actualizacion de datos ---


@pytest.mark.django_db
def test_actualizar_descarta_lo_calculado_sin_tocar_otras_claves():
    cache.set("iol_login", "pausado")
    values = iter([1, 2])

    def read():
        return _get_cached_selector_result("macro", lambda: next(values))

    assert (read(), read()) == (1, 1)
    invalidate_selector_cache()
    assert read() == 2
    assert cache.get("iol_login") == "pausado"


@pytest.mark.parametrize("fetch", ["fetch_usdars_mep", "fetch_usdars_ccl"])
def test_mep_y_ccl_leen_la_serie_historica(fetch):
    payload = [{"venta": 1652.7, "fecha": "2026-12-29"}, {"venta": 1667.5, "fecha": "2026-12-31"}]
    with patch("apps.core.services.market_data.fx_json_client.requests.get") as mock_get:
        mock_get.return_value.json.return_value = payload
        rows = getattr(FXJSONClient(), fetch)()

    assert rows[-1] == {"fecha": date(2026, 12, 31), "value": 1667.5}


def test_una_serie_sin_fecha_falla_en_vez_de_asignar_la_de_hoy():
    with patch("apps.core.services.market_data.fx_json_client.requests.get") as mock_get:
        mock_get.return_value.json.return_value = [{"venta": 1}]
        with pytest.raises(ValueError, match="Missing date"):
            FXJSONClient().fetch_usdars_mep()

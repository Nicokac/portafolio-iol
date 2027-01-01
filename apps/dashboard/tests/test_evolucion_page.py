from datetime import date

import pandas as pd
import pytest

from apps.dashboard.evolucion_page import build_evolucion_page


def serie(**valores):
    """serie(d2026_03_08=100.0)"""
    return pd.Series(list(valores.values()), index=pd.to_datetime([k[1:].replace("_", "-") for k in valores]))


def build(**overrides):
    vacia = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    data = {
        "patrimonio": vacia,
        "uva": vacia,
        "dolar": vacia,
        "volatilidad": {"warning": "insufficient_history", "observations": 3},
        "mercado": {},
        "mercado_hasta": None,
        "dias_requeridos": 20,
    }
    return build_evolucion_page(**{**data, **overrides})


def test_change_is_measured_in_pesos_real_and_dollars():
    page = build(
        patrimonio=serie(d2026_03_08=1000.0, d2026_12_31=1200.0),
        uva=serie(d2026_03_08=100.0, d2026_12_31=150.0),
        dolar=serie(d2026_03_06=10.0, d2026_12_30=10.0),
    )
    total = page["total"]

    assert total["monto"] == pytest.approx(200)
    assert total["pct"] == pytest.approx(20)
    assert total["pct_real"] == pytest.approx(-20)
    assert total["monto_real"] == pytest.approx(-300)
    assert total["inflacion"] == pytest.approx(50)
    assert total["pct_dolar"] == pytest.approx(20)
    assert (total["inicial_dolar"], total["final_dolar"]) == (100, 120)


def test_old_reference_data_is_not_used():
    page = build(
        patrimonio=serie(d2026_03_08=1000.0, d2026_12_31=1200.0),
        uva=serie(d2026_03_08=100.0, d2026_10_01=150.0),
    )

    assert page["total"]["pct_real"] is None
    assert page["total"]["pct_dolar"] is None
    assert page["grafico"]["dolar"] == []


def test_periods_without_a_nearby_start_are_reported_as_missing():
    page = build(patrimonio=serie(d2026_03_08=900.0, d2026_12_02=1000.0, d2026_12_24=1050.0, d2026_12_31=1100.0))

    assert [(fila["dias"], fila["desde"]) for fila in page["periodos"]] == [
        (7, date(2026, 12, 24)),
        (30, date(2026, 12, 2)),
    ]
    assert page["periodos_sin_datos"] == [90, 180, 365]


def test_market_comparison_needs_enough_real_prices():
    mercado = {
        "tracking_error_annualized": 12.0,
        "portfolio_return_period": 5.0,
        "benchmark_return_period": 4.0,
        "observations": 25,
    }

    assert build(mercado={**mercado, "benchmark_observations": 10})["metricas"]["mercado_lista"] is False
    metricas = build(mercado={**mercado, "benchmark_observations": 24})["metricas"]
    assert (metricas["mercado_lista"], metricas["mercado_referencia"]) == (True, 4.0)


def test_one_day_is_not_enough():
    page = build(patrimonio=serie(d2026_12_31=1000.0))

    assert page["tiene_datos"] is False
    assert page["metricas"]["dias"] == 3

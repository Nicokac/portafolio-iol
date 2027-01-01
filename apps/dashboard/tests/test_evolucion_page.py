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
    reemplazo = {**mercado, "benchmark_observations": 24, "fallback_source": "iol_historical_prices_proxy"}
    assert build(mercado=reemplazo)["metricas"]["mercado_lista"] is False


def test_one_day_is_not_enough():
    page = build(patrimonio=serie(d2026_12_31=1000.0))

    assert page["tiene_datos"] is False
    assert page["metricas"]["dias"] == 3


def test_contributions_and_withdrawals_are_not_gains():
    page = build(
        patrimonio=serie(d2026_12_01=1000.0, d2026_12_11=1600.0),
        uva=serie(d2026_12_01=100.0, d2026_12_06=100.0, d2026_12_11=110.0),
        dolar=serie(d2026_12_01=10.0, d2026_12_06=10.0, d2026_12_11=10.0),
        flujos=[
            {"fecha": date(2026, 12, 6), "simbolo": "", "monto": 600.0},
            {"fecha": date(2026, 12, 11), "simbolo": "", "monto": -100.0},
            {"fecha": date(2026, 12, 11), "simbolo": "RARO", "monto": None},
        ],
        cobertura=(date(2026, 12, 1), date(2026, 12, 11)),
    )
    total = page["total"]

    assert page["es_rendimiento"] and not page["falta_importar"]
    assert page["flujos_sin_valuar"] == ["RARO"]
    assert (total["aportes"], total["retiros"], total["monto"]) == (600, 100, 100)
    # Los 600 estuvieron la mitad del tiempo: se gano sobre 1300.
    assert total["pct"] == pytest.approx(100 / 1300 * 100)
    # 1600 iniciales y aportados valen 1760 con la inflacion, menos 100 retirados.
    assert total["monto_real"] == pytest.approx(1600 - (1760 - 100))
    assert page["grafico"]["inflacion"][-1]["valor"] == pytest.approx(1660)
    assert total["pct_dolar"] == pytest.approx(total["pct"])


def test_return_stops_where_the_imported_movements_end():
    patrimonio = serie(d2026_10_01=1000.0, d2026_11_01=1100.0, d2026_12_31=5000.0)

    page = build(patrimonio=patrimonio, cobertura=(date(2026, 9, 1), date(2026, 10, 31)))
    assert page["falta_importar"]
    assert (page["total"]["hasta"], page["total"]["monto"]) == (date(2026, 11, 1), 100)

    sin_cobertura = build(patrimonio=patrimonio, cobertura=(date(2026, 1, 1), date(2026, 2, 1)))
    assert not sin_cobertura["es_rendimiento"]
    assert sin_cobertura["total"]["monto"] == 4000

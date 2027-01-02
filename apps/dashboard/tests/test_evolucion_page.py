from datetime import date

import pandas as pd
import pytest

from apps.dashboard.evolucion_page import build_evolucion_page, build_riesgo_mensual


def serie(**valores):
    """serie(d2026_03_08=100.0)"""
    return pd.Series(list(valores.values()), index=pd.to_datetime([k[1:].replace("_", "-") for k in valores]))


def build(**overrides):
    vacia = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    data = {
        "patrimonio": vacia,
        "uva": vacia,
        "dolar": vacia,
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


def test_one_day_is_not_enough():
    page = build(patrimonio=serie(d2026_12_31=1000.0))

    assert page["tiene_datos"] is False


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


SUBAS = [0.02, -0.01] * 6


def meses_de_prueba(subas=SUBAS, inicial=1000.0, aporte_en=None, **cambios):
    """Un anio de meses con esas subas. En el mes `aporte_en` entran 500 a mitad de mes, que no son ganancia."""
    valor, meses, flujos = inicial, [], []
    for i, suba in enumerate(subas):
        inicio = pd.Timestamp("2025-01-01") + pd.DateOffset(months=i)
        fin = inicio + pd.offsets.MonthEnd(0)
        aporte = 500.0 if i == aporte_en else 0.0
        if aporte:
            flujos.append({"fecha": inicio.date().replace(day=15), "simbolo": "", "monto": aporte})
        ganancia = valor * suba
        valor += ganancia + aporte
        meses.append({"mes": inicio.date(), "hasta": fin.date(), "ganancia": ganancia,
                      "estimado_al_inicio": False, "estimado_al_final": False, **cambios})  # fmt: skip
    return meses, valor, flujos


def medir_riesgo(meses, final, flujos=(), **series):
    """Sin aclarar nada, todo queda quieto y la tasa es 36,5%."""
    dias = pd.date_range("2024-12-25", "2026-02-28")
    valores = {"dolar": 1000.0, "badlar": 36.5, "uva": 100.0, "spy": 50.0, "dividendos": 1.0}
    return build_riesgo_mensual(
        meses, final, list(flujos), **{**{k: pd.Series(v, index=dias) for k, v in valores.items()}, **series}
    )


def opciones(riesgo):
    return {opcion["clave"]: opcion for opcion in riesgo["opciones"]}


def test_monthly_risk_uses_the_gains_of_twelve_full_months():
    meses, final, _ = meses_de_prueba()
    riesgo = medir_riesgo(meses, final)
    esperada = float(pd.Series([2.0, -1.0] * 6).std()) * 12**0.5

    assert riesgo["falta"] is None
    assert riesgo["pesos"]["volatilidad"] == pytest.approx(esperada)
    assert riesgo["pesos"]["peor"] == pytest.approx(-1.0)
    assert (riesgo["desde"], riesgo["hasta"]) == (date(2025, 1, 1), date(2025, 12, 1))
    # Con el dolar quieto da lo mismo. La BADLAR de 36,5% son 36,5 puntos en los 365 dias.
    assert riesgo["dolares"]["volatilidad"] == pytest.approx(esperada)
    assert riesgo["sharpe"] == pytest.approx((0.5 * 12 - 36.5) / esperada)


def test_a_contribution_is_not_a_rise_in_monthly_risk():
    meses, final, flujos = meses_de_prueba([0.0] * 12, aporte_en=5)
    riesgo = medir_riesgo(meses, final, flujos)
    assert riesgo["pesos"]["volatilidad"] == pytest.approx(0)
    assert riesgo["sharpe"] is None


def test_a_dollar_jump_is_a_loss_only_in_dollars():
    meses, final, _ = meses_de_prueba([0.0] * 12)
    dolar = pd.Series(1000.0, index=pd.date_range("2024-12-25", "2025-12-31"))
    dolar[dolar.index >= "2025-07-10"] = 1250.0
    riesgo = medir_riesgo(meses, final, dolar=dolar)
    assert riesgo["pesos"]["peor"] == pytest.approx(0)
    assert riesgo["dolares"]["peor"] == pytest.approx(-20)
    assert riesgo["dolares"]["peor_mes"] == date(2025, 7, 1)


def test_the_current_month_is_left_out_of_monthly_risk():
    meses, final, _ = meses_de_prueba([*SUBAS, -0.5])
    meses[-1]["hasta"] = date(2026, 1, 15)
    riesgo = medir_riesgo(meses, final)
    assert riesgo["hasta"] == date(2025, 12, 1)
    assert riesgo["pesos"]["peor"] == pytest.approx(-1.0)


def test_monthly_risk_says_what_is_missing():
    vacia = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    meses, final, _ = meses_de_prueba()
    assert medir_riesgo(None, 1000.0) == {"falta": "movimientos"}
    assert medir_riesgo(*meses_de_prueba(SUBAS[:5])[:2]) == {"falta": "meses", "meses": 5}
    assert medir_riesgo(*meses_de_prueba(estimado_al_final=True)[:2]) == {"falta": "precios"}
    sin_valor = [{"fecha": date(2025, 3, 10), "simbolo": "AAA", "monto": None}]
    assert medir_riesgo(meses, final, sin_valor) == {"falta": "aportes"}
    # Sin dolar o sin tasa se muestra lo demas.
    riesgo = medir_riesgo(meses, final, dolar=vacia, badlar=vacia)
    assert riesgo["pesos"] and riesgo["dolares"] is None and riesgo["sharpe"] is None


def test_options_are_compared_over_the_same_months_in_pesos_and_dollars():
    meses, final, _ = meses_de_prueba([0.1] + [0.0] * 11)
    dias = pd.date_range("2024-12-25", "2026-02-28")
    desde_julio = (dias >= "2025-07-10").astype(float)
    riesgo = medir_riesgo(
        meses, final,
        dolar=pd.Series(1000.0 + 250.0 * desde_julio, index=dias),
        spy=pd.Series(50.0 + 10.0 * desde_julio, index=dias),
        dividendos=pd.Series(1.0 + 0.1 * desde_julio, index=dias),
        uva=pd.Series(100.0 + 30.0 * desde_julio, index=dias),
    )  # fmt: skip
    filas = opciones(riesgo)

    assert list(filas) == ["cartera", "spy", "tasa", "inflacion"]
    assert filas["cartera"]["pesos"]["acumulado"] == pytest.approx(10)
    assert filas["cartera"]["dolares"]["acumulado"] == pytest.approx((1.1 / 1.25 - 1) * 100)
    # 20% de precio y 10% de dividendos.
    assert filas["spy"]["pesos"]["acumulado"] == pytest.approx(32)
    assert filas["spy"]["dolares"]["acumulado"] == pytest.approx((1.32 / 1.25 - 1) * 100)
    assert filas["tasa"]["pesos"]["acumulado"] > 36.5
    assert filas["inflacion"]["pesos"]["acumulado"] == pytest.approx(30)
    assert filas["inflacion"]["dolares"] is None


def test_an_option_without_prices_at_a_month_end_does_not_hide_the_others():
    meses, final, _ = meses_de_prueba()
    spy = pd.Series(50.0, index=pd.date_range("2024-12-25", "2026-02-28"))
    con_hueco = spy[(spy.index < "2025-05-20") | (spy.index > "2025-06-02")]
    filas = opciones(medir_riesgo(meses, final, spy=con_hueco))
    assert filas["spy"]["pesos"] is None and filas["spy"]["dolares"] is None
    assert filas["cartera"]["pesos"] and filas["tasa"]["pesos"] and filas["inflacion"]["pesos"]
    # Un feriado largo no alcanza para descartarla.
    sin_feriado = spy[(spy.index < "2025-05-28") | (spy.index > "2025-06-02")]
    assert opciones(medir_riesgo(meses, final, spy=sin_feriado))["spy"]["pesos"]["acumulado"] == pytest.approx(0)

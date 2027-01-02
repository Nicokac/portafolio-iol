from datetime import date, timedelta

import pandas as pd
import pytest
from django.template.loader import render_to_string

from apps.core.models import BenchmarkSnapshot, IOLHistoricalPriceSnapshot, MacroSeriesSnapshot
from apps.core.services.retornos_activos import sin_cambios_de_ratio
from apps.dashboard import selectors

DESDE, HASTA = date(2024, 12, 20), date(2025, 12, 31)


def _meses():
    for mes in range(1, 13):
        inicio = pd.Timestamp(2025, mes, 1)
        yield {"mes": inicio.date(), "hasta": (inicio + pd.offsets.MonthEnd(0)).date(), "ganancia": 10.0,
               "estimado_al_inicio": False, "estimado_al_final": False}  # fmt: skip


@pytest.fixture
def precios(db):
    """El CEDEAR y SPY suben 20% en julio; el ajustado de SPY suma ademas 5% de dividendos."""
    dias = [DESDE + timedelta(days=i) for i in range((HASTA - DESDE).days + 1)]
    julio = date(2025, 7, 1)
    for serie, valor in (("usdars_mep", 1000), ("uva", 100), ("badlar_privada", 30)):
        MacroSeriesSnapshot.objects.bulk_create(
            MacroSeriesSnapshot(
                series_key=serie, source="test", external_id=serie, frequency="D", fecha=dia, value=valor
            )
            for dia in dias
        )
    IOLHistoricalPriceSnapshot.objects.bulk_create(
        IOLHistoricalPriceSnapshot(
            simbolo="SPY", mercado="bcba", source="yfinance", fecha=dia, close=120 if dia >= julio else 100
        )
        for dia in dias
    )
    BenchmarkSnapshot.objects.bulk_create(
        BenchmarkSnapshot(
            benchmark_key="cedear_usa", source="alpha_vantage", interval="weekly_adjusted", symbol="SPY", fecha=dia,
            close=600 if dia >= julio else 500, adjusted_close=630 if dia >= julio else 500, volume=1,
        )
        for dia in dias[::7]
    )  # fmt: skip


def test_the_stock_market_is_the_local_cedear_plus_dividends(precios):
    riesgo = selectors._get_riesgo_mensual(list(_meses()), {"hasta": HASTA, "final": 1120.0})
    filas = {opcion["clave"]: opcion for opcion in riesgo["opciones"]}
    assert filas["spy"]["pesos"]["acumulado"] == pytest.approx((1.2 * 1.05 - 1) * 100)
    assert filas["cartera"]["pesos"]["acumulado"] == pytest.approx(12)


def test_without_the_cedear_the_page_says_prices_are_missing(precios):
    IOLHistoricalPriceSnapshot.objects.all().delete()
    riesgo = selectors._get_riesgo_mensual(list(_meses()), {"hasta": HASTA, "final": 1120.0})
    content = render_to_string("dashboard/analisis.html", {"evolucion": {"riesgo": riesgo}})
    tabla = content[content.index('id="evolucion-opciones"') :]
    assert tabla.count("Faltan precios") == 1
    assert "12,0%" in tabla


def test_a_ratio_change_does_not_move_the_level():
    precios = pd.Series([100.0, 110.0, 11.0, 12.0], index=pd.date_range("2025-01-06", periods=4))
    assert sin_cambios_de_ratio(precios).tolist() == pytest.approx([10.0, 11.0, 11.0, 12.0])

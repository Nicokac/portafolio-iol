from datetime import datetime, time, timedelta

import pandas as pd
import pytest
from django.utils import timezone

from apps.core.models import IOLHistoricalPriceSnapshot, MacroSeriesSnapshot
from apps.core.services.retornos_activos import (
    MIN_RUEDAS,
    _sin_dias_de_pago,
    calcular_variaciones,
    get_retornos_activos,
)
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


def _ruedas(cantidad):
    return [dia.date() for dia in pd.bdate_range(end=timezone.localdate(), periods=cantidad)]


def _precio(indice, base=100):
    return base * (1.02 if indice % 2 else 1)


def _guardar_historial(simbolo, cantidad, *, source="iol", mercado="bcba", base=100):
    IOLHistoricalPriceSnapshot.objects.bulk_create(
        IOLHistoricalPriceSnapshot(
            simbolo=simbolo, mercado=mercado, source=source, fecha=fecha, close=_precio(indice, base)
        )
        for indice, fecha in enumerate(_ruedas(cantidad))
    )


def _guardar_fondo(simbolo, fecha, precio, *, moneda="peso_Argentino", valorizado=1000):
    ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=timezone.make_aware(datetime.combine(fecha, time(23, 30))),
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=simbolo,
        cantidad=10,
        comprometido=0,
        disponible_inmediato=10,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=precio,
        ppc=1,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=valorizado,
        pais_titulo="Argentina",
        mercado="bcba",
        tipo="FondoComundeInversion",
        moneda=moneda,
    )


def _guardar_mep(cantidad):
    MacroSeriesSnapshot.objects.bulk_create(
        MacroSeriesSnapshot(
            series_key="usdars_mep",
            source="fx_json",
            external_id="usdars_mep",
            frequency="daily",
            fecha=timezone.localdate() - timedelta(days=dias),
            value=1000 + dias % 3,
        )
        for dias in range(cantidad)
    )


def test_daily_changes_skip_weekends_gaps_and_ratio_changes():
    precios = pd.Series(
        {
            "2026-06-05": 100.0,  # viernes
            "2026-06-06": 100.0,  # sabado: precio repetido
            "2026-06-08": 110.0,  # lunes: +10%
            "2026-06-09": 55.0,  # cambio de ratio 2 a 1
            "2026-06-10": 66.0,  # +20%
            "2026-06-25": 90.0,  # quince dias sin precio
            "2026-06-26": 0.0,  # precio invalido
        }
    )
    precios.index = pd.to_datetime(precios.index)

    variaciones = calcular_variaciones(precios)

    assert [(dia.day, round(valor, 4)) for dia, valor in variaciones.items()] == [(8, 0.1), (10, 0.2)]


def test_bond_payment_days_are_not_volatility():
    fechas = pd.bdate_range("2026-06-25", "2026-07-20")
    precios = pd.Series([101300.0 if fecha < pd.Timestamp("2026-07-08") else 87800.0 for fecha in fechas], index=fechas)
    variaciones = calcular_variaciones(precios)

    assert _sin_dias_de_pago("GD30", variaciones).abs().max() == 0
    assert _sin_dias_de_pago("GGAL", variaciones).abs().max() > 0.13


@pytest.mark.django_db
def test_requires_a_minimum_of_trading_days():
    _guardar_historial("JUSTO", MIN_RUEDAS + 1)
    _guardar_historial("POCO", MIN_RUEDAS)

    assert list(get_retornos_activos(["JUSTO", "POCO", "NADA"]).columns) == ["JUSTO"]


@pytest.mark.django_db
def test_does_not_mix_sources_nor_markets():
    _guardar_historial("KO", 100, source="yfinance")
    _guardar_historial("KO", 70, base=500)
    _guardar_historial("KO", 200, source="yfinance", mercado="NYSE", base=900)

    retornos = get_retornos_activos(["KO"])["KO"]

    assert len(retornos) == 99
    assert retornos.abs().max() == pytest.approx(0.02)


@pytest.mark.django_db
def test_frozen_prices_are_not_zero_risk():
    IOLHistoricalPriceSnapshot.objects.bulk_create(
        IOLHistoricalPriceSnapshot(simbolo="QUIETO", mercado="bcba", fecha=fecha, close=100) for fecha in _ruedas(100)
    )

    assert get_retornos_activos(["QUIETO"]).empty


@pytest.mark.django_db
def test_dollar_fund_moves_with_the_mep_and_peso_fund_waits():
    _guardar_mep(372)
    _guardar_fondo("EN_USD", timezone.localdate(), 1.1, moneda="dolar_Estadounidense")
    _guardar_fondo("EN_PESOS", timezone.localdate(), 40)

    retornos = get_retornos_activos(["EN_USD", "EN_PESOS"])

    assert list(retornos.columns) == ["EN_USD"]
    assert retornos["EN_USD"].std() > 0


@pytest.mark.django_db
def test_peso_fund_uses_its_own_price_once_it_has_enough_days():
    for indice, fecha in enumerate(_ruedas(MIN_RUEDAS + 1)):
        # El monto salta por aportes; el precio de la cuota, no.
        _guardar_fondo("EN_PESOS", fecha, _precio(indice), valorizado=1000 * (1 + indice % 5))

    retornos = get_retornos_activos(["EN_PESOS"])["EN_PESOS"]

    assert retornos.abs().max() == pytest.approx(0.02)

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pandas as pd
import pytest
from django.utils import timezone

from apps.core.models import BenchmarkSnapshot, MacroSeriesSnapshot
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.core.services.patrimonio_history import build_patrimonio_series, daily_returns, dia_local
from apps.core.services.performance.tracking_error import TrackingErrorService
from apps.core.services.performance.twr_service import TWRService
from apps.core.services.risk.volatility_service import VolatilityService
from apps.operaciones_iol.models import OperacionIOL
from apps.portafolio_iol.models import ActivoPortafolioSnapshot, PortfolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot


def foto(dias_atras, total):
    return PortfolioSnapshot.objects.create(
        fecha=timezone.localdate() - timedelta(days=dias_atras),
        total_iol=total,
        liquidez_operativa=0,
        cash_management=0,
        portafolio_invertido=0,
        rendimiento_total=0,
        exposicion_usa=0,
        exposicion_argentina=0,
    )


def resumen(momento, **overrides):
    data = {
        "fecha_extraccion": momento,
        "numero_cuenta": "1",
        "tipo_cuenta": "inversion_Argentina_Pesos",
        "moneda": "peso_Argentino",
        "disponible": 0,
        "comprometido": 0,
        "saldo": 0,
        "titulos_valorizados": 0,
        "total": 0,
        "estado": "operable",
    }
    return ResumenCuentaSnapshot.objects.create(**{**data, **overrides})


def activo(momento, simbolo, tipo, valorizado):
    return ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=momento,
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=simbolo,
        cantidad=1,
        comprometido=0,
        disponible_inmediato=1,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=valorizado,
        ppc=valorizado,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=valorizado,
        pais_titulo="argentina",
        mercado="bcba",
        tipo=tipo,
        plazo="t1",
        moneda="peso_Argentino",
    )


@pytest.mark.django_db
def test_account_summary_replaces_wrong_snapshots():
    ahora = timezone.now()
    foto(5, 900)
    foto(1, 400)  # Foto guardada sin la liquidez.
    resumen(ahora - timedelta(days=2), total_en_pesos=1000)
    resumen(ahora - timedelta(days=1), total_en_pesos=1010)

    assert build_patrimonio_series(30).tolist() == [900, 1000, 1010]


@pytest.mark.django_db
def test_day_with_missing_positions_is_skipped():
    ahora = timezone.now()
    resumen(ahora - timedelta(days=3), total_en_pesos=1000)
    resumen(ahora - timedelta(days=2), disponible=5, titulos_valorizados=990)
    resumen(ahora - timedelta(days=1), total_en_pesos=1010)

    assert build_patrimonio_series(30).tolist() == [1000, 1010]


def test_night_sync_belongs_to_the_local_day():
    assert dia_local(datetime(2026, 3, 14, 1, 47, tzinfo=dt_timezone.utc)).isoformat() == "2026-03-13"


@pytest.mark.django_db
def test_jump_between_distant_dates_is_not_a_daily_return():
    fechas = pd.to_datetime(["2026-03-19", "2026-03-20", "2026-03-24", "2027-01-01"])

    assert daily_returns(pd.Series([100.0, 110.0, 99.0, 200.0], index=fechas)).round(4).tolist() == [0.1, -0.1]


@pytest.mark.django_db
def test_twr_annualizes_by_calendar_days_and_ignores_purchases():
    foto(300, 1000)
    foto(0, 1030)
    OperacionIOL.objects.create(
        numero="1",
        fecha_orden=timezone.now(),
        tipo="Compra",
        estado="terminada",
        mercado="bcba",
        simbolo="SPY",
        modalidad="precio_Mercado",
        monto_operado=500,
    )

    result = TWRService().calculate_twr(days=365)

    assert result["twr_total_return"] == 3.0
    assert result["twr_annualized_return"] == pytest.approx(3.66, abs=0.02)


@pytest.mark.django_db
def test_volatility_needs_twenty_daily_changes():
    for dia in range(20):
        foto(dia, 1000 + (dia % 2) * 10)
    assert VolatilityService().calculate_volatility(days=60)["observations"] == 19

    foto(20, 1000)
    assert VolatilityService().calculate_volatility(days=60)["sample_size"] == 20


@pytest.mark.django_db
def test_funds_and_caucion_are_compared_with_the_local_rate():
    ahora = timezone.now()
    activo(ahora, "FONDO", "FondoComundeInversion", 300)
    activo(ahora, "CAUCION", "CAUCIONESPESOS", 200)
    activo(ahora, "ACCION", "ACCIONES", 500)

    weights = TrackingErrorService()._infer_weights_from_portfolio()

    assert weights["liquidez"] == pytest.approx(0.5)
    assert weights["cedear_usa"] == pytest.approx(0.5)


@pytest.mark.django_db
def test_dollar_returns_between_requested_dates():
    for fecha, valor in (("2026-03-09", 100), ("2026-03-10", 110), ("2026-03-12", 121)):
        MacroSeriesSnapshot.objects.create(
            series_key="usdars_oficial", source="bcra", external_id="5", frequency="daily", fecha=fecha, value=valor
        )
    fechas = pd.to_datetime(["2026-03-10", "2026-03-11", "2026-03-12", "2026-06-01"])

    result = LocalMacroSeriesService().build_fx_returns(fechas)

    assert result.iloc[:3].round(4).tolist() == [0.1, 0.0, 0.1]
    assert pd.isna(result.iloc[3])


@pytest.mark.django_db
def test_benchmark_accumulates_the_days_between_requested_dates():
    for fecha, valor in (("2026-03-09", 100), ("2026-03-10", 110), ("2026-03-11", 121), ("2026-03-12", 121)):
        BenchmarkSnapshot.objects.create(
            benchmark_key="cedear_usa",
            symbol="SPY",
            source="alpha_vantage",
            interval="daily",
            fecha=fecha,
            close=valor,
            adjusted_close=valor,
        )
    fechas = pd.to_datetime(["2026-03-09", "2026-03-11", "2026-03-12"])

    result = BenchmarkSeriesService().build_daily_returns("cedear_usa", fechas)

    assert result.iloc[1:].round(4).tolist() == [0.21, 0.0]

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from apps.core.models import BenchmarkSnapshot
from apps.core.services.analytics_v2.expected_return_service import ExpectedReturnService
from apps.core.services.analytics_v2.schemas import NormalizedPosition
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.core.services.flujos_externos import get_tasa_caucion
from apps.operaciones_iol.models import ImportacionMovimientos, MovimientoCaucion

HISTORY = {"annual_return_pct": 8.0, "since": date(2000, 1, 7)}


def _position(symbol, value=100, *, asset_type="equity", sector="Tecnologia", currency="ARS"):
    return NormalizedPosition(
        symbol=symbol,
        description=symbol,
        market_value=float(value),
        weight_pct=0.0,
        sector=sector,
        country="USA",
        asset_type=asset_type,
        currency=currency,
    )


def _calculate(positions, context=None, *, history=HISTORY, caucion=None):
    return ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: positions),
        benchmark_service=SimpleNamespace(get_long_term_return=lambda key: history),
        macro_service=SimpleNamespace(get_context_summary=lambda: context or {}),
        caucion_rate_loader=lambda: caucion,
    ).calculate()


def _by_bucket(result):
    return {item["bucket_key"]: item for item in result["by_bucket"]}


def test_expected_return_service_handles_empty_portfolio():
    result = _calculate([])

    assert result["expected_return_pct"] is None
    assert result["real_expected_return_pct"] is None
    assert result["by_bucket"] == []
    assert "empty_portfolio" in result["metadata"]["warnings"]
    assert result["metadata"]["confidence"] == "low"


@pytest.mark.parametrize(
    ("position", "bucket"),
    [
        (_position("AAPL"), "equity_beta"),
        (_position("EE.UU.", currency="USD"), "equity_beta"),
        (_position("GD30", asset_type="bond", sector="Soberano"), "fixed_income_ar"),
        (_position("TZXM7", asset_type="bond", sector="CER"), "fixed_income_cer"),
        (_position("TX26", asset_type="bond", sector="unknown"), "fixed_income_cer"),
        (_position("S31G6", asset_type="bond", sector="unknown"), "fixed_income_ars"),
        (_position("ADBAICA", asset_type="fci", sector="Cash Mgmt"), "funds_ars"),
        (_position("IOLDOLD", asset_type="fci", currency="USD"), "funds_usd"),
        (_position("CAUCIÓN COLOCADORA", asset_type="cash"), "liquidity_ars"),
        (_position("Efectivo en dólares", asset_type="cash", currency="USD"), "cash_usd"),
    ],
)
def test_cada_activo_va_al_grupo_que_le_corresponde(position, bucket):
    assert list(_by_bucket(_calculate([position]))) == [bucket]


def test_cada_grupo_usa_su_referencia_y_el_total_las_pondera():
    positions = [
        _position("SPY", 500),
        _position("GD30", 200, asset_type="bond", sector="Soberano"),
        _position("TZXM7", 100, asset_type="bond", sector="CER"),
        _position("ADBAICA", 100, asset_type="fci"),
        _position("CAUCIÓN COLOCADORA", 100, asset_type="cash"),
    ]
    result = _calculate(positions, {"uva_annualized_pct_30d": 25.0, "riesgo_pais_arg": 600}, caucion=20.0)
    buckets = _by_bucket(result)

    # 8% en dolares con 2,5% de inflacion de EE.UU.; los bonos, 4% mas la mitad de 6%.
    assert buckets["equity_beta"]["real_expected_return_pct"] == pytest.approx(5.37, abs=0.01)
    assert buckets["fixed_income_ar"]["real_expected_return_pct"] == pytest.approx(4.39, abs=0.01)
    assert buckets["fixed_income_cer"]["expected_return_pct"] == pytest.approx(31.25)
    assert buckets["funds_ars"]["real_expected_return_pct"] == 0.0
    assert buckets["liquidity_ars"]["expected_return_pct"] == 20.0
    assert result["expected_return_pct"] == pytest.approx(
        sum(item["weight_pct"] / 100 * item["expected_return_pct"] for item in buckets.values()), abs=0.02
    )
    assert buckets["equity_beta"]["assumption"] == "Bolsa de EE.UU. desde 2000: 8,0% en dólares"
    assert result["metadata"]["confidence"] == "high"
    assert result["metadata"]["warnings"] == []


def test_sin_referencias_usa_supuestos_fijos_y_baja_la_confianza():
    positions = [
        _position("SPY"),
        _position("GD30", asset_type="bond", sector="Soberano"),
        _position("CAUCIÓN COLOCADORA", asset_type="cash"),
    ]
    result = _calculate(positions, {"ipc_nacional_variation_yoy": 20.0}, history=None)
    buckets = _by_bucket(result)

    assert buckets["equity_beta"]["basis_reference"] == "static:cedear_usa_usd"
    assert buckets["fixed_income_ar"]["basis_reference"] == "static:bonos_ar_usd"
    assert buckets["liquidity_ars"]["basis_reference"] == "static:caucion_rate_fallback"
    assert result["metadata"]["confidence"] == "medium"
    assert "ipc_nacional_variation_yoy" in result["metadata"]["limitations"]


def test_sin_cauciones_recientes_usa_badlar():
    result = _calculate([_position("CAUCIÓN", asset_type="cash")], {"badlar_privada": 24.0})

    assert result["by_bucket"][0]["assumption"] == "Tasa BADLAR"
    assert result["expected_return_pct"] == 24.0


def test_sin_inflacion_no_hay_retorno_real_y_lo_que_depende_de_ella_no_pesa():
    result = _calculate([_position("SPY"), _position("ADBAICA", 300, asset_type="fci")])

    assert result["real_expected_return_pct"] is None
    assert result["expected_return_pct"] == 8.0
    assert "missing_inflation_reference" in result["metadata"]["warnings"]
    assert result["metadata"]["confidence"] == "medium"


@pytest.mark.django_db
@pytest.mark.parametrize(("years", "expected"), [(20, 7.18), (5, None)])
def test_el_largo_plazo_pide_diez_anios_de_historia(years, expected):
    for fecha, price in ((date(2000, 1, 7), 100), (date(2000 + years, 1, 7), 400)):
        BenchmarkSnapshot.objects.create(
            benchmark_key="cedear_usa", symbol="SPY", source="alpha_vantage", interval="weekly_adjusted",
            fecha=fecha, close=1, adjusted_close=price,
        )

    result = BenchmarkSeriesService().get_long_term_return("cedear_usa")

    if expected is None:
        assert result is None
    else:
        assert result["annual_return_pct"] == pytest.approx(expected, abs=0.01)


@pytest.mark.django_db
def test_la_tasa_de_caucion_pesa_por_plata_y_dias_y_necesita_cauciones_recientes():
    hoy = timezone.localdate()
    assert get_tasa_caucion() is None
    ImportacionMovimientos.objects.create(
        desde=hoy - timedelta(days=200), hasta=hoy, con_cauciones=True
    )
    # Diez dias al 0,5%: renovada todo el anio da 1,005 ** 36,5.
    for tipo, dias, monto in (("COLOCACION", 20, 1000), ("LIQUIDACION", 10, 1005)):
        MovimientoCaucion.objects.create(
            tipo=getattr(MovimientoCaucion.Tipo, tipo), fecha=hoy - timedelta(days=dias), monto=monto, moneda="ARS", numero=1
        )

    assert get_tasa_caucion() == pytest.approx((1.005**36.5 - 1) * 100)
    assert get_tasa_caucion(dias=5) is None


def test_expected_return_service_build_recommendation_signals_detects_real_weak_and_liquidity_drag():
    service = ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: []),
    )
    service.calculate = lambda: {
        "expected_return_pct": 11.5,
        "real_expected_return_pct": -3.0,
        "by_bucket": [
            {
                "bucket_key": "equity_beta",
                "weight_pct": 45.0,
                "expected_return_pct": 18.0,
                "basis_reference": "benchmark:cedear_usa:daily_trailing_40",
            },
            {
                "bucket_key": "liquidity_ars",
                "weight_pct": 35.0,
                "expected_return_pct": 10.0,
                "basis_reference": "macro:badlar_privada_latest_annual_rate",
            },
        ],
    }

    signal_keys = {signal["signal_key"] for signal in service.build_recommendation_signals()}

    assert "expected_return_real_weak" in signal_keys
    assert "expected_return_liquidity_drag" in signal_keys


def test_expected_return_service_build_recommendation_signals_detects_nominal_weak_when_real_is_missing():
    service = ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: []),
    )
    service.calculate = lambda: {
        "expected_return_pct": 10.0,
        "real_expected_return_pct": None,
        "by_bucket": [
            {
                "bucket_key": "equity_beta",
                "weight_pct": 70.0,
                "expected_return_pct": 10.0,
                "basis_reference": "static:sp500",
            }
        ],
    }

    signal_keys = {signal["signal_key"] for signal in service.build_recommendation_signals()}

    assert "expected_return_nominal_weak" in signal_keys


def test_expected_return_service_build_recommendation_signals_returns_empty_for_empty_buckets():
    service = ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: []),
    )
    service.calculate = lambda: {"by_bucket": []}

    assert service.build_recommendation_signals() == []


def test_expected_return_service_build_recommendation_signals_skips_when_thresholds_are_not_met():
    service = ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: []),
    )
    service.calculate = lambda: {
        "expected_return_pct": 15.0,
        "real_expected_return_pct": 2.0,
        "by_bucket": [
            {
                "bucket_key": "equity_beta",
                "weight_pct": 55.0,
                "expected_return_pct": 16.0,
                "basis_reference": "benchmark:cedear_usa:daily_trailing_60",
            },
            {
                "bucket_key": "liquidity_ars",
                "weight_pct": 20.0,
                "expected_return_pct": 13.0,
                "basis_reference": "macro:badlar_privada_latest_annual_rate",
            },
        ],
    }

    assert service.build_recommendation_signals() == []

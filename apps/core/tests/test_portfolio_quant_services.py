import numpy as np
import pandas as pd
import pytest
from django.utils import timezone

from apps.core.services.portfolio.covariance_service import CovarianceService
from apps.core.services.portfolio.optimizer_markowitz import MarkowitzOptimizer
from apps.core.services.portfolio.risk_parity_service import RiskParityService
from apps.core.services.portfolio_optimizer import PortfolioOptimizer
from apps.portafolio_iol.models import ActivoPortafolioSnapshot


def _make_snapshot(fecha, simbolo, valorizado, *, precio=100):
    ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=fecha,
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=simbolo,
        cantidad=10,
        comprometido=0,
        disponible_inmediato=10,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=precio,
        ppc=90,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=valorizado,
        pais_titulo="USA",
        mercado="BCBA",
        tipo="CEDEARS",
        moneda="ARS",
    )


def _make_price_history(simbolo, *, ruedas=70, compra_en=None):
    """Precio que sube 1% y baja 1%. Desde `compra_en` se tiene el doble, al mismo precio."""
    dias = pd.bdate_range(end=pd.Timestamp(timezone.localdate()), periods=ruedas)
    for i, dia in enumerate(dias):
        precio = 100 if i % 2 else 101
        cantidad = 20 if compra_en is not None and i >= compra_en else 10
        fecha = timezone.make_aware(dia.to_pydatetime().replace(hour=12))
        _make_snapshot(fecha, simbolo, precio * cantidad, precio=precio)


@pytest.mark.django_db
def test_buying_more_is_not_a_return():
    _make_price_history("AAPL")
    _make_price_history("SPY", compra_en=30)

    model_inputs = CovarianceService().build_model_inputs(["SPY", "AAPL"])

    assert list(model_inputs["returns"].columns) == ["SPY", "AAPL"]
    assert model_inputs["observations"] == 69
    assert model_inputs["returns"]["SPY"].abs().max() < 0.011
    cov = model_inputs["covariance_matrix"]
    assert cov.shape == (2, 2)
    assert np.isclose(cov[0, 0], cov[1, 1])


@pytest.mark.django_db
def test_covariance_service_reports_insufficient_history():
    _make_price_history("AAPL", ruedas=10)

    model_inputs = CovarianceService().build_model_inputs(["AAPL", "SPY"])

    assert model_inputs["warning"] == "insufficient_history"
    assert model_inputs["covariance_matrix"].size == 0


@pytest.mark.django_db
@pytest.mark.parametrize("calcular", [
    lambda optimizer, activos: optimizer.optimize_risk_parity(activos),
    lambda optimizer, activos: optimizer.optimize_markowitz(activos, 0.1),
])
def test_optimizer_says_which_assets_it_left_out(calcular):
    _make_price_history("AAPL")
    _make_price_history("SPY")

    completo = calcular(PortfolioOptimizer(), ["AAPL", "SPY"])
    parcial = calcular(PortfolioOptimizer(), ["AAPL", "SPY", "NUEVO"])

    assert "warning" not in completo
    assert parcial["sin_historial"] == ["NUEVO"]
    assert parcial["activos"] == ["AAPL", "SPY"]
    assert "NUEVO" in parcial["warning"]


def test_daily_matrix_uses_the_last_snapshot_of_each_day():
    filas = pd.DataFrame(
        [("2026-01-05 12:00", "AAPL", 1000), ("2026-01-05 16:00", "AAPL", 1050), ("2026-01-06 12:00", "AAPL", 1200)],
        columns=["fecha_extraccion", "simbolo", "valorizado"],
    )
    filas["fecha_extraccion"] = pd.to_datetime(filas["fecha_extraccion"])

    matriz = CovarianceService._build_daily_price_matrix(filas, ["AAPL"])  # noqa: SLF001
    retornos = CovarianceService._build_returns_from_price_matrix(matriz)  # noqa: SLF001

    assert list(matriz["AAPL"]) == [1050, 1200]
    assert np.isclose(retornos.iloc[0]["AAPL"], (1200 - 1050) / 1050)


def test_markowitz_optimizer_returns_normalized_weights():
    expected_returns = np.array([0.10, 0.07, 0.05])
    covariance = np.array(
        [
            [0.04, 0.01, 0.00],
            [0.01, 0.03, 0.00],
            [0.00, 0.00, 0.01],
        ]
    )

    weights = MarkowitzOptimizer().optimize(expected_returns, covariance, target_return=0.08)

    assert len(weights) == 3
    assert np.isclose(weights.sum(), 1.0)
    assert np.all(weights >= 0)


def test_markowitz_optimizer_handles_empty_and_single_asset_inputs():
    optimizer = MarkowitzOptimizer()

    assert optimizer.optimize(np.array([]), np.array([])).size == 0
    assert np.array_equal(optimizer.optimize(np.array([0.1]), np.array([[0.04]])), np.array([1.0]))


def test_markowitz_optimizer_uses_max_sharpe_when_target_is_missing():
    expected_returns = np.array([0.10, 0.07])
    covariance = np.array([[0.04, 0.01], [0.01, 0.03]])

    weights = MarkowitzOptimizer().optimize(expected_returns, covariance)

    assert np.isclose(weights.sum(), 1.0)
    assert np.all(weights >= 0)


def test_markowitz_optimizer_falls_back_when_system_is_degenerate():
    expected_returns = np.array([0.10, 0.10])
    covariance = np.array([[0.04, 0.00], [0.00, 0.04]])

    weights = MarkowitzOptimizer().optimize(expected_returns, covariance, target_return=0.10)

    assert np.isclose(weights.sum(), 1.0)
    assert np.all(weights >= 0)


def test_markowitz_normalize_long_only_defaults_to_equal_weights_for_non_positive_total():
    weights = MarkowitzOptimizer._normalize_long_only(np.array([-2.0, -1.0, 0.0]))

    assert np.allclose(weights, np.array([1 / 3, 1 / 3, 1 / 3]))


def test_risk_parity_service_returns_inverse_vol_weights():
    covariance = np.array(
        [
            [0.09, 0.00, 0.00],
            [0.00, 0.04, 0.00],
            [0.00, 0.00, 0.01],
        ]
    )

    weights = RiskParityService().optimize(covariance)

    assert len(weights) == 3
    assert np.isclose(weights.sum(), 1.0)
    assert weights[2] > weights[1] > weights[0]


def test_risk_parity_service_handles_empty_and_single_asset_inputs():
    service = RiskParityService()

    assert service.optimize(np.array([])).size == 0
    assert np.array_equal(service.optimize(np.array([[0.09]])), np.array([1.0]))

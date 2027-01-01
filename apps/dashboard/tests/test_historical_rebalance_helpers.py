from datetime import timedelta

import pytest
from django.utils import timezone

from apps.dashboard.historical_rebalance import (
    build_senales_rebalanceo,
    build_snapshot_coverage_summary,
    get_objetivos_rebalanceo,
    mapear_sector_a_categoria,
)
from apps.portafolio_iol.models import PortfolioSnapshot


def test_mapear_sector_a_categoria_reuses_expected_bucket_names():
    assert mapear_sector_a_categoria("Utilities") == "Defensivos"
    assert mapear_sector_a_categoria("Indice") == "ETF core"
    assert mapear_sector_a_categoria("Argentina") == "Argentina"
    assert mapear_sector_a_categoria("Índice") == "ETF core"
    assert mapear_sector_a_categoria("Tecnología / Semiconductores") == "Tecnologia"


def test_build_senales_rebalanceo_reports_target_sectors_without_positions():
    result = build_senales_rebalanceo(
        concentracion_patrimonial={},
        concentracion_sectorial={"Tecnología": 100.0},
        latest_portafolio_data=[],
    )

    assert [item["sector"] for item in result["sectorial_sobreponderado"]] == ["Tecnologia"]
    assert {item["sector"] for item in result["sectorial_subponderado"]} == {"ETF core", "Bonos", "Defensivos"}


def test_get_objetivos_rebalanceo_exposes_expected_targets():
    objetivos = get_objetivos_rebalanceo()

    assert objetivos["patrimonial"]["Liquidez"] == 20.0
    assert objetivos["patrimonial"]["Invertido"] == 80.0
    assert objetivos["sectorial"]["Defensivos"] == 12.5


def test_build_senales_rebalanceo_detects_overweights_underweights_and_large_positions():
    result = build_senales_rebalanceo(
        concentracion_patrimonial={"Liquidez": 40.0, "Invertido": 55.0},
        concentracion_sectorial={"Utilities": 20.0, "Tecnologia": 8.0, "Salud": 1.0},
        latest_portafolio_data=[],
    )

    assert result["patrimonial_sobreponderado"][0]["categoria"] == "Liquidez"
    assert result["patrimonial_subponderado"][0]["categoria"] == "Invertido"
    assert result["sectorial_sobreponderado"][0]["sector"] == "Defensivos"
    assert any(item["sector"] == "Salud" for item in result["sectorial_subponderado"])
    assert result["posiciones_mayor_peso"] == []


@pytest.mark.django_db
def test_build_snapshot_coverage_summary_reports_sufficient_history():
    today = timezone.now().date()
    for days_ago, total in (
        (14, 1000),
        (10, 1100),
        (7, 1200),
        (4, 1300),
        (0, 1400),
    ):
        PortfolioSnapshot.objects.create(
            fecha=today - timedelta(days=days_ago),
            total_iol=total,
            liquidez_operativa=200,
            cash_management=100,
            portafolio_invertido=700,
            rendimiento_total=0.0,
            exposicion_usa=50.0,
            exposicion_argentina=50.0,
        )

    summary = build_snapshot_coverage_summary(days=30)

    assert summary["snapshots_count"] == 5
    assert summary["history_span_days"] == 14
    assert summary["is_sufficient_for_volatility"] is True
    assert summary["status"] == "ok"

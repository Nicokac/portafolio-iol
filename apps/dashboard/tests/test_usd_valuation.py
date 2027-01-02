"""Valuacion en pesos de dolares, cuenta de EE.UU. y clasificacion de FCI (D-012)."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.utils import timezone

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.account_valuation import (
    convert_usd_positions_to_ars,
    get_implied_usd_ars_rate,
    get_total_cuentas_ars,
    get_us_account_titles_usd,
    get_us_account_total_usd,
    get_usd_ars_rate,
)
from apps.core.services.local_macro_series_service import LocalMacroSeriesService
from apps.dashboard.historical_rebalance import build_evolucion_historica
from apps.dashboard.portfolio_distribution import (
    build_concentracion_patrimonial,
    build_distribucion_moneda_operativa,
)
from apps.dashboard.portfolio_enrichment import build_dashboard_kpis, build_portafolio_enriquecido
from apps.dashboard.selectors import get_dashboard_kpis
from apps.dashboard.tests.test_selectors import make_activo, make_resumen
from apps.portafolio_iol.models import ActivoPortafolioSnapshot, PortfolioSnapshot

US_ACCOUNT = "inversion_Estados_Unidos_Dolares"


def _cuenta(moneda, total, *, total_en_pesos=None, tipo="inversion_Argentina", disponible=0, titulos=0):
    return SimpleNamespace(
        moneda=moneda,
        tipo_cuenta=tipo,
        total=Decimal(str(total)),
        total_en_pesos=None if total_en_pesos is None else Decimal(str(total_en_pesos)),
        disponible=Decimal(str(disponible)),
        titulos_valorizados=Decimal(str(titulos)),
        saldos_detalle=[],
    )


def _resumen_iol(fecha=None):
    """10.000 ARS + US$ 100 a 1.500, mas US$ 50 (40 en titulos) en la cuenta de EE.UU."""
    total = Decimal("160000")
    return [
        _cuenta("peso_Argentino", 10000, total_en_pesos=total, disponible=1000),
        _cuenta("dolar_Estadounidense", 100, total_en_pesos=total, disponible=20),
        _cuenta("dolar_Estadounidense", 50, total_en_pesos=total, tipo=US_ACCOUNT, disponible=10, titulos=40),
    ]


def _macro(series_key, fecha, value):
    MacroSeriesSnapshot.objects.create(
        series_key=series_key, source="test", external_id=series_key, frequency="daily", fecha=fecha, value=value
    )


def _snapshot(fecha, total):
    PortfolioSnapshot.objects.create(
        fecha=fecha, total_iol=total, liquidez_operativa=0, cash_management=0, portafolio_invertido=total,
        rendimiento_total=0, exposicion_usa=50, exposicion_argentina=50,
    )


def test_implied_rate_ignores_us_account():
    resumen = _resumen_iol()

    assert get_implied_usd_ars_rate(resumen) == Decimal("1500.00")
    assert get_us_account_total_usd(resumen) == Decimal("50")
    assert get_us_account_titles_usd(resumen) == Decimal("40")


@pytest.mark.parametrize("usd_total,total_en_pesos", [(9, 23500), (100, None), (100, 5000)])
def test_implied_rate_is_none_when_it_cannot_be_trusted(usd_total, total_en_pesos):
    resumen = [
        _cuenta("ARS", 10000, total_en_pesos=total_en_pesos),
        _cuenta("USD", usd_total, total_en_pesos=total_en_pesos),
    ]
    assert get_implied_usd_ars_rate(resumen) is None


@pytest.mark.django_db
def test_rate_falls_back_to_mep_then_official_respecting_date():
    assert get_usd_ars_rate([]) is None
    _macro("usdars_oficial", date(2026, 3, 1), 1400)
    assert get_usd_ars_rate([]) == Decimal("1400")
    _macro("usdars_mep", date(2026, 3, 10), 1450)
    _macro("usdars_mep", date(2026, 3, 20), 1480)
    assert get_usd_ars_rate([]) == Decimal("1480")
    assert get_usd_ars_rate([], as_of=date(2026, 3, 15)) == Decimal("1450")
    # Ese MEP ya es viejo para hoy: antes se usa el tipo de cambio de IOL.
    assert get_usd_ars_rate(_resumen_iol()) == Decimal("1500.00")
    assert get_usd_ars_rate(_resumen_iol(), as_of=date(2026, 3, 22)) == Decimal("1480")


def test_total_restates_iol_dollars_at_the_given_rate():
    resumen = _resumen_iol()

    # 10.000 ARS + US$ 150 a 1.600, aunque IOL haya sumado los suyos a 1.500.
    assert get_total_cuentas_ars(resumen, Decimal("1600")) == Decimal("250000")
    assert get_total_cuentas_ars(resumen, Decimal("1500")) == Decimal("235000")
    assert get_total_cuentas_ars([_cuenta("ARS", 10)], Decimal("1500")) is None


def test_convert_positions_only_touches_usd():
    usd = SimpleNamespace(simbolo="A", moneda="dolar_Estadounidense", valorizado=Decimal("2"), ganancia_dinero=Decimal("-1"))
    ars = SimpleNamespace(simbolo="B", moneda="peso_Argentino", valorizado=Decimal("2"), ganancia_dinero=Decimal("1"))

    convert_usd_positions_to_ars([usd, ars], Decimal("1500"))

    assert (usd.valorizado, usd.ganancia_dinero) == (Decimal("3000"), Decimal("-1500"))
    assert (ars.valorizado, ars.ganancia_dinero) == (Decimal("2"), Decimal("1"))


def test_kpis_broker_total_matches_modelled_total_with_us_account():
    # Total local 160.000 = 129.000 en titulos + 1.000 ARS + US$ 20 a 1.500.
    activo = SimpleNamespace(
        simbolo="YPFD", tipo="ACCIONES", valorizado=Decimal("129000"), ganancia_dinero=Decimal("0")
    )
    clasificado = {"liquidez": [], "fci_cash_management": [], "inversion": [{"activo": activo}]}
    resumen = _resumen_iol()
    resumen[2].disponible = Decimal("0")
    resumen[2].titulos_valorizados = Decimal("50")

    kpis = build_dashboard_kpis([activo], clasificado, resumen, Decimal("1500"))

    assert kpis["cash_usd"] == Decimal("20")
    assert kpis["cash_usd_en_pesos"] == Decimal("30000")
    assert kpis["titulos_eeuu"] == Decimal("75000")
    assert kpis["total_iol"] == Decimal("235000")
    assert kpis["total_patrimonio_modelado"] == kpis["total_iol"] == kpis["total_iol_legacy_calculated"]
    assert sum(build_concentracion_patrimonial(kpis=kpis).values()) == Decimal("100")


@pytest.mark.django_db
def test_selector_values_usd_positions_without_changing_the_database():
    fecha = timezone.now()
    make_resumen(fecha, moneda="peso_Argentino", disponible=10000, total_en_pesos=Decimal("160000"))
    make_resumen(
        fecha, numero_cuenta="456", moneda="dolar_Estadounidense", disponible=0, total=100,
        total_en_pesos=Decimal("160000"),
    )
    make_activo(fecha, "BPOC7", Decimal("100"), moneda="dolar_Estadounidense")

    kpis = get_dashboard_kpis()

    assert kpis["portafolio_invertido"] == Decimal("150000")
    assert kpis["total_patrimonio_modelado"] == kpis["total_iol"] == Decimal("160000")
    assert ActivoPortafolioSnapshot.objects.get(simbolo="BPOC7").valorizado == Decimal("100")


@pytest.mark.django_db
def test_operating_currency_distribution_includes_iol_cash_in_pesos():
    result = build_distribucion_moneda_operativa(
        portafolio=[], resumen=_resumen_iol(), usd_ars_rate=Decimal("1500")
    )
    assert result == {"ARS": 1000.0, "USD": 45000.0}


@pytest.mark.django_db
@pytest.mark.parametrize("simbolo,bloque", [
    ("ADBAICA", "inversion"), ("IOLPORA", "inversion"), ("PRPEDOB", "fci_cash_management"),
])
def test_fci_classification(simbolo, bloque):
    activo = make_activo(timezone.now(), simbolo, Decimal("100"), tipo="FondoComundeInversion")
    result = build_portafolio_enriquecido([activo], {})
    buckets = ("liquidez", "fci_cash_management", "inversion")
    assert [key for key in buckets if result[key]] == [bloque]


@pytest.mark.django_db
def test_evolution_uses_only_the_last_sync_of_the_day():
    last = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=1)
    for fecha, valor in ((last - timedelta(days=1), 800), (last - timedelta(hours=2), 900), (last, 1000)):
        make_activo(fecha, "YPFD", Decimal(valor))
        make_resumen(fecha, disponible=100)

    assert [float(v) for v in build_evolucion_historica(days=5)["total_iol"]] == [900.0, 1100.0]


def _ytd_context():
    return LocalMacroSeriesService(bcra_client=Mock(), datos_client=Mock()).get_context_summary(
        total_iol=3000, usd_ars_rate=Decimal("1500")
    )


@pytest.mark.django_db
def test_stale_snapshot_is_not_a_year_end_baseline():
    _snapshot(date(2026, 3, 21), 1000)
    _snapshot(date(2027, 1, 1), 1100)
    _macro("ipc_nacional", date(2025, 12, 1), 100)
    _macro("ipc_nacional", date(2026, 2, 1), 106)

    context = _ytd_context()

    assert context["portfolio_return_ytd_base_date"] != date(2026, 3, 21)
    assert context["portfolio_return_ytd_is_partial"] is True
    assert context["portfolio_return_ytd_real"] is None
    assert context["portfolio_excess_ytd_vs_badlar"] is None
    assert context["total_iol_usd"] == 2.0


@pytest.mark.django_db
@pytest.mark.parametrize("latest,expected", [(date(2026, 3, 15), 3.77), (date(2026, 6, 30), None)])
def test_real_ytd_requires_inflation_for_the_same_period(latest, expected):
    _snapshot(date(2025, 12, 30), 1000)
    _snapshot(latest, 1100)
    _macro("ipc_nacional", date(2025, 12, 1), 100)
    _macro("ipc_nacional", date(2026, 2, 1), 106)

    context = _ytd_context()

    assert context["portfolio_return_ytd_nominal"] == 10.0
    assert context["portfolio_return_ytd_real"] == expected


import pytest
from django.utils import timezone

from apps.core.models import MacroSeriesSnapshot
from apps.core.services.analytics_v2.scenario_analysis_service import ScenarioAnalysisService
from apps.core.services.analytics_v2.stress_fragility_service import StressFragilityService
from apps.parametros.models import ParametroActivo
from apps.portafolio_iol.models import ActivoPortafolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot


def _make_asset_snapshot(fecha, simbolo, valorizado, *, tipo="ACCIONES", moneda="peso_Argentino"):
    return ActivoPortafolioSnapshot.objects.create(
        fecha_extraccion=fecha,
        pais_consulta="argentina",
        simbolo=simbolo,
        descripcion=f"Activo {simbolo}",
        cantidad=10,
        comprometido=0,
        disponible_inmediato=10,
        puntos_variacion=0,
        variacion_diaria=0,
        ultimo_precio=100,
        ppc=90,
        ganancia_porcentaje=0,
        ganancia_dinero=0,
        valorizado=valorizado,
        pais_titulo="Argentina",
        mercado="BCBA",
        tipo=tipo,
        moneda=moneda,
    )


@pytest.mark.django_db
def test_scenario_analysis_returns_empty_payload_for_empty_portfolio():
    result = ScenarioAnalysisService().analyze("spy_down_10")

    assert result["by_asset"] == []
    assert result["metadata"]["warnings"] == ["empty_portfolio"]
    assert result["total_impact_money"] == 0.0


@pytest.mark.django_db
def test_scenario_analysis_invalid_scenario_raises():
    with pytest.raises(ValueError, match="Unknown scenario_key"):
        ScenarioAnalysisService().analyze("invalid")


@pytest.mark.django_db
def test_scenario_analysis_calculates_total_and_group_impacts():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="AAPL",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="KO",
        sector="Consumo defensivo",
        bloque_estrategico="Dividendos",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="AL30",
        sector="Soberano",
        bloque_estrategico="Argentina",
        pais_exposicion="Argentina",
        tipo_patrimonial="Bond",
    )

    fecha = now
    _make_asset_snapshot(fecha, "AAPL", 1000, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "KO", 500, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "AL30", 500, tipo="TitulosPublicos", moneda="peso_Argentino")

    result = ScenarioAnalysisService().analyze("spy_down_10")

    assert result["scenario"]["scenario_key"] == "spy_down_10"
    assert len(result["by_asset"]) == 3
    assert round(sum(item["estimated_impact_money"] for item in result["by_asset"]), 2) == result["total_impact_money"]
    assert any(group["key"] == "Tecnologia" for group in result["by_sector"])
    assert any(group["key"] == "USA" for group in result["by_country"])


@pytest.mark.django_db
def test_scenario_analysis_stronger_spy_shock_produces_larger_loss():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="SPY",
        sector="Indice",
        bloque_estrategico="Core",
        pais_exposicion="USA",
        tipo_patrimonial="ETF",
    )

    _make_asset_snapshot(now, "SPY", 1000, tipo="CEDEARS", moneda="dolar_Estadounidense")

    mild = ScenarioAnalysisService().analyze("spy_down_10")
    severe = ScenarioAnalysisService().analyze("spy_down_20")

    assert severe["total_impact_money"] < mild["total_impact_money"]
    assert severe["total_impact_pct"] < mild["total_impact_pct"]


@pytest.mark.django_db
def test_scenario_analysis_top_negative_contributors_are_sorted():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="AAPL",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="MSFT",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="KO",
        sector="Consumo defensivo",
        bloque_estrategico="Dividendos",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )

    fecha = now
    _make_asset_snapshot(fecha, "AAPL", 1500, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "MSFT", 1200, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "KO", 300, tipo="ACCIONES", moneda="dolar_Estadounidense")

    result = ScenarioAnalysisService().analyze("tech_shock")

    top = result["top_negative_contributors"]
    assert top[0]["estimated_impact_money"] <= top[1]["estimated_impact_money"]
    assert top[0]["symbol"] == "AAPL"


@pytest.mark.django_db
def test_scenario_analysis_em_stress_hits_emerging_exposure():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="EWZ",
        sector="Indice",
        bloque_estrategico="Brasil",
        pais_exposicion="Brasil",
        tipo_patrimonial="ETF",
    )
    ParametroActivo.objects.create(
        simbolo="EEM",
        sector="Indice",
        bloque_estrategico="Emergentes",
        pais_exposicion="EM",
        tipo_patrimonial="ETF",
    )
    ParametroActivo.objects.create(
        simbolo="KO",
        sector="Consumo defensivo",
        bloque_estrategico="Dividendos",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )

    _make_asset_snapshot(now, "EWZ", 800, tipo="CEDEARS", moneda="dolar_Estadounidense")
    _make_asset_snapshot(now, "EEM", 700, tipo="CEDEARS", moneda="dolar_Estadounidense")
    _make_asset_snapshot(now, "KO", 500, tipo="ACCIONES", moneda="dolar_Estadounidense")

    result = ScenarioAnalysisService().analyze("em_stress")
    impacts = {item["symbol"]: item for item in result["by_asset"]}

    assert impacts["EWZ"]["estimated_impact_money"] < 0
    assert impacts["EEM"]["estimated_impact_money"] < 0
    assert impacts["KO"]["estimated_impact_money"] == 0.0
    assert any(group["key"] == "Brasil" for group in result["by_country"])
    assert any(group["key"] == "EM" for group in result["by_country"])


@pytest.mark.django_db
def test_scenario_analysis_does_not_over_shock_cash_like_positions():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="ADBAICA",
        sector="Cash Mgmt",
        bloque_estrategico="Liquidez",
        pais_exposicion="Argentina",
        tipo_patrimonial="FCI",
    )
    ParametroActivo.objects.create(
        simbolo="CAU1",
        sector="Liquidez",
        bloque_estrategico="Liquidez",
        pais_exposicion="Argentina",
        tipo_patrimonial="Cash",
    )

    fecha = now
    _make_asset_snapshot(fecha, "ADBAICA", 1000, tipo="FondoComundeInversion", moneda="peso_Argentino")
    _make_asset_snapshot(fecha, "CAU1", 1000, tipo="CAUCIONESPESOS", moneda="peso_Argentino")

    result = ScenarioAnalysisService().analyze("argentina_stress")
    impacts = {item["symbol"]: item for item in result["by_asset"]}

    assert impacts["ADBAICA"]["estimated_impact_money"] == 0.0
    assert impacts["CAU1"]["estimated_impact_money"] == 0.0


@pytest.mark.django_db
def test_scenario_analysis_marks_missing_metadata_warning():
    fecha = timezone.now()
    _make_asset_snapshot(fecha, "UNKNOWN", 1000, tipo="ACCIONES", moneda="dolar_Estadounidense")

    result = ScenarioAnalysisService().analyze("spy_down_10")

    assert "missing_metadata:UNKNOWN" in result["metadata"]["warnings"]
    assert result["metadata"]["confidence"] == "medium"


@pytest.mark.django_db
def test_scenario_analysis_returns_expected_contract_keys():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="AAPL",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    _make_asset_snapshot(now, "AAPL", 1000, tipo="ACCIONES", moneda="dolar_Estadounidense")

    result = ScenarioAnalysisService().analyze("tech_shock")

    assert set(result.keys()) == {
        "scenario_key",
        "total_impact_pct",
        "total_impact_money",
        "by_asset",
        "by_sector",
        "by_country",
        "top_negative_contributors",
        "metadata",
        "scenario",
        "total_impact_usd_pct",
        "total_impact_usd_money",
    }
    assert set(result["by_asset"][0].keys()) == {
        "symbol",
        "market_value",
        "estimated_impact_pct",
        "estimated_impact_money",
        "transmission_channel",
    }
    assert set(result["metadata"].keys()) == {
        "methodology",
        "data_basis",
        "limitations",
        "confidence",
        "warnings",
    }


@pytest.mark.django_db
def test_scenario_analysis_builds_recommendation_signals_for_tech_and_liquidity_buffer():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="AAPL",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="MSFT",
        sector="Tecnologia",
        bloque_estrategico="Growth",
        pais_exposicion="USA",
        tipo_patrimonial="Equity",
    )
    ParametroActivo.objects.create(
        simbolo="ADBAICA",
        sector="Cash Mgmt",
        bloque_estrategico="Liquidez",
        pais_exposicion="Argentina",
        tipo_patrimonial="FCI",
    )

    fecha = now
    _make_asset_snapshot(fecha, "AAPL", 1000, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "MSFT", 1000, tipo="ACCIONES", moneda="dolar_Estadounidense")
    _make_asset_snapshot(fecha, "ADBAICA", 800, tipo="FondoComundeInversion", moneda="peso_Argentino")

    signals = ScenarioAnalysisService().build_recommendation_signals()
    keyed = {signal["signal_key"]: signal for signal in signals}

    assert "scenario_vulnerability_tech" in keyed
    assert keyed["scenario_vulnerability_tech"]["severity"] == "high"
    assert "scenario_liquidity_buffer" in keyed
    assert keyed["scenario_liquidity_buffer"]["evidence"]["cash_like_weight_pct"] == pytest.approx(28.57, abs=0.01)


@pytest.mark.django_db
def test_scenario_analysis_builds_argentina_and_ars_devaluation_signals():
    now = timezone.now()

    ParametroActivo.objects.create(
        simbolo="TX26",
        sector="CER",
        bloque_estrategico="Argentina",
        pais_exposicion="Argentina",
        tipo_patrimonial="Bond",
    )
    ParametroActivo.objects.create(
        simbolo="YPFD",
        sector="Energia",
        bloque_estrategico="Argentina",
        pais_exposicion="Argentina",
        tipo_patrimonial="Equity",
    )

    fecha = now
    _make_asset_snapshot(fecha, "TX26", 1200, tipo="TitulosPublicos", moneda="peso_Argentino")
    _make_asset_snapshot(fecha, "YPFD", 800, tipo="ACCIONES", moneda="peso_Argentino")

    signals = ScenarioAnalysisService().build_recommendation_signals()
    keyed = {signal["signal_key"]: signal for signal in signals}

    assert keyed["scenario_vulnerability_argentina"]["severity"] == "high"
    assert keyed["scenario_vulnerability_argentina"]["evidence"]["scenario_key"] == "argentina_stress"
    assert keyed["scenario_vulnerability_ars_devaluation"]["severity"] == "high"
    assert keyed["scenario_vulnerability_ars_devaluation"]["evidence"]["scenario_key"] == "ars_devaluation"


@pytest.mark.django_db
def test_scenario_analysis_build_recommendation_signals_returns_empty_for_empty_portfolio():
    assert ScenarioAnalysisService().build_recommendation_signals() == []


def _make_account(fecha, tipo_cuenta, moneda, *, disponible, titulos, total_en_pesos=None):
    return ResumenCuentaSnapshot.objects.create(
        fecha_extraccion=fecha, numero_cuenta="1", tipo_cuenta=tipo_cuenta, moneda=moneda, disponible=disponible,
        comprometido=0, saldo=disponible, titulos_valorizados=titulos, total=disponible + titulos,
        total_en_pesos=total_en_pesos, estado="operable",
    )


@pytest.fixture
def cartera_con_cuenta_de_eeuu():
    """$1.000.000 en total, con el dolar a $1.000: la mitad en AL30 y la otra mitad fuera del portafolio."""
    now = timezone.now()
    MacroSeriesSnapshot.objects.create(
        series_key="usdars_mep", source="test", external_id="mep", frequency="daily",
        fecha=timezone.localdate(), value=1000,
    )
    ParametroActivo.objects.create(
        simbolo="AL30", sector="Soberano", bloque_estrategico="Argentina", pais_exposicion="Argentina", tipo_patrimonial="Bond",
    )
    _make_asset_snapshot(now, "AL30", 500000, tipo="TitulosPublicos")
    _make_account(now, "inversion_Argentina_Pesos", "peso_Argentino", disponible=100000, titulos=500000)
    _make_account(now, "inversion_Argentina_Dolares", "dolar_Estadounidense", disponible=100, titulos=0)
    _make_account(now, "inversion_Estados_Unidos_Dolares", "dolar_Estadounidense", disponible=0, titulos=300)


@pytest.mark.django_db
def test_scenarios_include_cash_and_us_account(cartera_con_cuenta_de_eeuu):
    service = ScenarioAnalysisService()
    result = service.analyze("spy_down_20")
    values = {item["symbol"]: item["market_value"] for item in result["by_asset"]}

    assert values == {"AL30": 500000, "EE.UU.": 300000, "Efectivo en dólares": 100000, "Efectivo en pesos": 100000}
    # 20% de EE.UU. y 4% del bono; sin devaluacion, en dolares es el mismo porcentaje.
    assert result["total_impact_money"] == -80000
    assert (result["total_impact_usd_pct"], result["total_impact_usd_money"]) == (-8.0, -80.0)
    assert service._get_cash_like_weight_pct(service._load_patrimonio_positions()) == 20.0
    # El resto de los analisis sigue mirando solo el portafolio.
    assert [position.symbol for position in service._load_current_positions()] == ["AL30"]


@pytest.mark.django_db
def test_local_crisis_loses_in_dollars_even_if_it_gains_in_pesos(cartera_con_cuenta_de_eeuu):
    devaluation = ScenarioAnalysisService().analyze("ars_devaluation")
    crisis = StressFragilityService().calculate("local_crisis_severe")

    # Solo los pesos quietos pierden contra el dolar: 1.180.000 / 1.200 contra 1.000 dolares.
    assert devaluation["total_impact_pct"] == 18.0
    assert (devaluation["total_impact_usd_pct"], devaluation["total_impact_usd_money"]) == (-1.67, -16.67)
    # AL30 pierde 16% en pesos y 30% en dolares; lo que esta en dolares sube 20%.
    assert crisis["total_loss_money"] == 0.0
    assert (crisis["total_loss_usd_pct"], crisis["total_loss_usd_money"]) == (-16.67, -166.67)
    assert crisis["fragility_score"] > 60


@pytest.mark.django_db
def test_worst_crisis_has_the_dollar_change_of_every_asset(cartera_con_cuenta_de_eeuu):
    worst = StressFragilityService().get_worst_crisis()

    assert worst["stress_key"] == "local_crisis_severe"
    assert round(worst["change"], 4) == -0.1667
    assert {symbol: round(item["change"], 4) for symbol, item in worst["assets"].items()} == {
        "AL30": -0.3, "EE.UU.": 0.0, "Efectivo en dólares": 0.0, "Efectivo en pesos": -0.1667,
    }


@pytest.mark.django_db
def test_worst_crisis_is_none_without_positions():
    assert StressFragilityService().get_worst_crisis() is None

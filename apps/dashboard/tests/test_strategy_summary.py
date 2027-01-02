import pytest
from django.utils import timezone

from apps.core.services.risk.stress_test_service import StressTestService
from apps.dashboard.analytics_v2_builders import build_analytics_v2_dashboard_summary
from apps.dashboard.strategy_summary import (
    build_composicion,
    build_objetivos,
    build_objetivos_sector,
    build_objetivos_tras_aporte,
    get_fragility_level,
)
from apps.portafolio_iol.models import ActivoPortafolioSnapshot
from apps.resumen_iol.models import ResumenCuentaSnapshot

PAISES = {"USA": 40.0, "Argentina": 20.0, "Brasil": 3.0, "EM": 2.0, "Europa": 5.0}
TARGETS = {"liquidez": 20.0, "usa": 40.0, "argentina": 30.0, "emerging": 10.0}


def test_composicion_uses_the_same_total_in_the_three_tables():
    composicion = build_composicion(
        distribucion_sector={"Tecnología": 30.0, "Tecnología / Semiconductores": 10.0, "Salud": 30.0},
        distribucion_pais=PAISES,
        distribucion_tipo={"Equity": 70.0},
        liquidez=10.0,
        titulos_eeuu=20.0,
    )

    for tabla in composicion.values():
        assert sum(row["pct"] for row in tabla) == pytest.approx(100.0)
        assert [row["pct"] for row in tabla] == sorted((row["pct"] for row in tabla), reverse=True)
    assert composicion["sector"][0] == {"label": "Tecnología", "pct": 40.0}
    assert composicion["pais"][0] == {"label": "Estados Unidos", "pct": 60.0}


def test_composicion_groups_small_sectors():
    composicion = build_composicion(
        distribucion_sector={f"S{i}": 10.0 + i for i in range(12)},
        distribucion_pais={},
        distribucion_tipo={},
        liquidez=0.0,
        titulos_eeuu=0.0,
    )

    assert len(composicion["sector"]) == 9
    assert composicion["sector"][-1]["label"] == "Otros (4)"


def test_objetivos_reports_excess_shortfall_and_in_range():
    rows = {
        row["key"]: row
        for row in build_objetivos(
            distribucion_pais=PAISES, liquidez=10.0, titulos_eeuu=20.0, targets=TARGETS, tolerancia=5.0
        )
    }

    assert (rows["usa"]["actual"], rows["usa"]["estado"], rows["usa"]["monto"]) == (65.0, "sobra", 25.0)
    assert (rows["liquidez"]["actual"], rows["liquidez"]["estado"]) == (10.0, "falta")
    assert rows["argentina"]["estado"] == "falta"
    assert (rows["emerging"]["actual"], rows["emerging"]["estado"]) == (5.0, "ok")


def _tras_aporte(compras, aporte=100.0, **extra):
    datos = {
        "distribucion_pais": PAISES, "liquidez": 10.0, "titulos_eeuu": 20.0, "targets": TARGETS, "tolerancia": 5.0,
        "paises": {"GGAL": "Argentina"}, **extra,
    }
    return {row["key"]: row for row in build_objetivos_tras_aporte(compras=compras, aporte=aporte, **datos)}


def test_contribution_goes_to_each_country_and_the_rest_to_liquidity():
    rows = _tras_aporte([{"symbol": "GGAL", "amount": 60.0}])

    # De 100 a 200: Argentina pasa de 20 a 80 y la liquidez de 10 a 50.
    assert (rows["argentina"]["antes"], rows["argentina"]["actual"], rows["argentina"]["se_acerca"]) == (20, 40, False)
    assert (rows["liquidez"]["antes"], rows["liquidez"]["actual"], rows["liquidez"]["se_acerca"]) == (10, 25, True)
    assert (rows["usa"]["antes"], rows["usa"]["actual"], rows["usa"]["se_acerca"]) == (65, 32.5, True)
    assert sum(row["actual"] for row in rows.values()) == pytest.approx(100)


def test_without_purchases_the_whole_contribution_is_liquidity():
    assert _tras_aporte([])["liquidez"]["actual"] == pytest.approx(55)
    assert PAISES["Argentina"] == 20.0


def test_unclassified_purchase_only_changes_the_total():
    rows = _tras_aporte([{"symbol": "NUEVO", "amount": 100.0}])

    assert [rows[key]["actual"] for key in ("liquidez", "usa", "argentina", "emerging")] == [5, 32.5, 10, 2.5]


def test_no_contribution_or_portfolio_has_no_rows():
    assert _tras_aporte([], aporte=0) == {}
    assert _tras_aporte([], distribucion_pais={}, liquidez=0.0, titulos_eeuu=0.0) == {}


def test_empty_portfolio_has_no_rows():
    assert build_objetivos(
        distribucion_pais={}, liquidez=0.0, titulos_eeuu=0.0, targets=TARGETS, tolerancia=5.0
    ) == []


def test_objetivos_sector_groups_sectors_and_reports_the_rest():
    resultado = build_objetivos_sector(
        distribucion_sector={"Tecnología": 300.0, "Salud": 50.0, "Utilities": 50.0, "FCI": 400.0, "Minería": 200.0},
        targets={"Tecnologia": 20.0, "Bonos": 10.0, "Defensivos": 12.0},
        tolerancia=5.0,
    )

    assert [(fila["label"], fila["actual"], fila["estado"]) for fila in resultado["filas"]] == [
        ("Tecnología", 30.0, "sobra"),
        ("Bonos", 0.0, "falta"),
        ("Defensivos", 10.0, "ok"),
    ]
    assert [round(fila["monto"]) for fila in resultado["filas"]] == [100, 100, 20]
    assert resultado["sin_objetivo_pct"] == pytest.approx(60.0)
    assert resultado["sin_objetivo"] == ["Fondos comunes (FCI)", "Minería"]


def test_objetivos_sector_without_positions_or_targets():
    assert build_objetivos_sector(distribucion_sector={}, targets={"Bonos": 10.0}, tolerancia=5.0)["filas"] == []
    resultado = build_objetivos_sector(distribucion_sector={"Índice": 10.0}, targets={}, tolerancia=5.0)
    assert (resultado["filas"], resultado["sin_objetivo"]) == ([], ["Fondos de índice"])


@pytest.mark.parametrize(("score", "level"), [(None, None), (10, "Baja"), (30, "Media"), (61.8, "Alta")])
def test_fragility_level(score, level):
    assert get_fragility_level(score) == level


def test_summary_reports_the_worst_of_all_scenarios_and_stresses():
    metadata = {"confidence": "high", "warnings": []}
    impacts = {"argentina_stress": -8.2, "tech_shock": -6.5, "spy_down_20": -12.8, "ars_devaluation": 9.0}
    stresses = {"local_crisis_severe": 0.8, "usa_crash_severe": -12.8}

    class Service:
        def build_recommendation_signals(self, **kwargs):
            return []

        def calculate(self, stress_key=None):
            return {
                "scenario_key": stress_key,
                "fragility_score": 62.0,
                "total_loss_pct": stresses.get(stress_key),
                "metadata": metadata,
            }

        def analyze(self, key):
            return {"total_impact_pct": impacts[key], "total_impact_money": impacts[key] * 100, "metadata": metadata}

        def list_scenarios(self):
            return [{"scenario_key": key, "label": key.upper()} for key in impacts]

        def list_stresses(self):
            return [{"stress_key": key, "label": key.upper()} for key in stresses]

        def __getattr__(self, name):
            return lambda *args: ""

    service = Service()
    summary = build_analytics_v2_dashboard_summary(
        resolved_risk={"covariance_result": {}, "active_result": {"metadata": metadata}},
        base_risk_service=service,
        scenario_service=service,
        factor_service=service,
        explanation_service=service,
        stress_service=service,
        expected_return_service=service,
        local_macro_service=service,
        scenario_catalog_service=service,
        stress_catalog_service=service,
    )

    assert summary["scenario_analysis"]["worst_key"] == "spy_down_20"
    assert summary["scenario_analysis"]["worst_impact_pct"] == -12.8
    assert summary["stress_testing"]["scenario_key"] == "usa_crash_severe"


@pytest.mark.django_db
def test_stress_test_converts_usd_positions_and_cash():
    fecha = timezone.now()
    common = {
        "fecha_extraccion": fecha, "pais_consulta": "argentina", "descripcion": "x", "cantidad": 1,
        "comprometido": 0, "disponible_inmediato": 1, "puntos_variacion": 0, "variacion_diaria": 0,
        "ultimo_precio": 1, "ppc": 1, "ganancia_porcentaje": 0, "ganancia_dinero": 0,
        "pais_titulo": "x", "mercado": "BCBA",
    }
    ActivoPortafolioSnapshot.objects.create(
        **common, simbolo="AAPL", tipo="CEDEARS", moneda="peso_Argentino", valorizado=100000
    )
    ActivoPortafolioSnapshot.objects.create(
        **common, simbolo="FONDO", tipo="FondoComundeInversion", moneda="dolar_Estadounidense", valorizado=100
    )
    account = {"fecha_extraccion": fecha, "numero_cuenta": "1", "comprometido": 0, "saldo": 0,
               "titulos_valorizados": 0, "margen_descubierto": 0, "estado": "operable"}
    ResumenCuentaSnapshot.objects.create(
        **account, tipo_cuenta="inversion_Argentina_Pesos", moneda="peso_Argentino",
        disponible=0, total=0, total_en_pesos=200000,
    )
    ResumenCuentaSnapshot.objects.create(
        **account, tipo_cuenta="inversion_Argentina_Dolares", moneda="dolar_Estadounidense",
        disponible=0, total=200, total_en_pesos=200000,
    )

    result = StressTestService().run_all()

    # Dolar implicito: 1.000. La mitad de la cartera cae 15%.
    assert result["equity_drop_15"]["impact_portfolio_pct"] == -7.5

"""Calculos y veredicto de Planeacion (D-016)."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
from django.urls import reverse
from django.utils import timezone

from apps.core.models import BenchmarkSnapshot
from apps.core.services.analytics_v2 import RiskContributionService, ScenarioAnalysisService
from apps.core.services.analytics_v2.expected_return_service import ExpectedReturnService
from apps.core.services.analytics_v2.schemas import NormalizedPosition
from apps.core.services.benchmark_series_service import BenchmarkSeriesService
from apps.dashboard.decision_engine import (
    _build_decision_macro_state,
    _build_decision_portfolio_state,
    _build_decision_verdict,
)
from apps.dashboard.monthly_contribution import MIN_MONTHLY_CONTRIBUTION, resolve_monthly_contribution
from apps.dashboard.portfolio_enrichment import build_portfolio_scope_summary
from apps.dashboard.selectors import get_objetivos_tras_aporte, get_planeacion_incremental_context
from apps.dashboard.tests.test_selectors import make_activo, make_resumen
from apps.parametros.models import ConfiguracionDashboard, ParametroActivo


def _benchmark(fecha, close, *, interval="daily"):
    BenchmarkSnapshot.objects.create(
        benchmark_key="cedear_usa", symbol="SPY", source="alpha_vantage", interval=interval,
        fecha=fecha, close=close, adjusted_close=close,
    )


def _returns(dates, *, interval="daily"):
    return BenchmarkSeriesService(client=Mock()).build_returns("cedear_usa", pd.to_datetime(dates), interval=interval)


# --- Series de referencia ---


@pytest.mark.django_db
def test_no_repite_la_ultima_variacion_despues_del_ultimo_dato():
    _benchmark(date(2026, 3, 19), 100)
    _benchmark(date(2026, 3, 20), 98)

    returns = _returns(["2026-03-20", "2026-03-23", "2026-03-24", "2026-12-31"])

    assert returns.iloc[0] == pytest.approx(-0.02)
    assert returns.iloc[1:].isna().all()


@pytest.mark.django_db
def test_un_feriado_no_mueve_el_precio_y_un_hueco_queda_sin_dato():
    for fecha, close in [(date(2026, 3, 18), 100), (date(2026, 3, 20), 110), (date(2026, 8, 3), 200), (date(2026, 8, 4), 202)]:
        _benchmark(fecha, close)

    returns = _returns(["2026-03-19", "2026-03-20", "2026-05-04", "2026-08-03", "2026-08-04"])

    assert returns.loc["2026-03-20"] == pytest.approx(0.10)
    assert returns.loc["2026-08-04"] == pytest.approx(0.01)
    assert returns.loc[["2026-05-04", "2026-08-03"]].isna().all()


@pytest.mark.django_db
def test_el_feriado_entre_dos_ruedas_rinde_cero():
    for fecha, close in [(date(2026, 3, 17), 100), (date(2026, 3, 18), 100), (date(2026, 3, 20), 110)]:
        _benchmark(fecha, close)

    assert _returns(["2026-03-19", "2026-03-20"]).iloc[0] == 0.0


@pytest.mark.django_db
def test_el_cierre_semanal_de_un_miercoles_vale_para_ese_viernes():
    for fecha, close in [(date(2026, 3, 6), 100), (date(2026, 3, 13), 110), (date(2026, 3, 18), 121)]:
        _benchmark(fecha, close, interval="weekly_adjusted")

    returns = _returns(["2026-03-13", "2026-03-20", "2026-03-27"], interval="weekly_adjusted")

    assert returns.iloc[:2].tolist() == pytest.approx([0.10, 0.10])
    assert pd.isna(returns.iloc[2])


# --- Retorno esperado ---


def _expected_return(context):
    position = NormalizedPosition(
        symbol="SPY", description="SPY", market_value=100.0, weight_pct=100.0, sector="Indice", country="USA",
        asset_type="equity", strategic_bucket="Core", patrimonial_type="Equity", currency="ARS", gain_pct=0.0, gain_money=0.0,
    )
    return ExpectedReturnService(
        positions_loader=SimpleNamespace(_load_patrimonio_positions=lambda: [position]),
        benchmark_service=SimpleNamespace(
            get_long_term_return=lambda key: {"annual_return_pct": 10.0, "since": date(2000, 1, 7)}
        ),
        macro_service=SimpleNamespace(get_context_summary=lambda: context),
        caucion_rate_loader=lambda: None,
    ).calculate()


def test_retorno_en_dolares_se_pasa_a_pesos_antes_de_descontar_inflacion():
    result = _expected_return({"uva_annualized_pct_30d": 40.0})

    # 10% en dolares contra 2,5% de inflacion de EE.UU.: el retorno real no depende de la inflacion local.
    assert result["real_expected_return_pct"] == pytest.approx(7.32, abs=0.02)
    assert result["expected_return_pct"] == pytest.approx(50.24, abs=0.01)


def test_macro_vieja_baja_la_confianza():
    old = timezone.localdate() - timedelta(days=60)

    result = _expected_return({"uva_annualized_pct_30d": 40.0, "uva_date": old})

    assert result["metadata"]["confidence"] == "low"
    assert f"stale_macro_reference:uva:{old.isoformat()}" in result["metadata"]["warnings"]


@pytest.mark.django_db
def test_riesgo_y_escenarios_valuan_en_pesos_las_posiciones_en_dolares():
    fecha = timezone.now()
    make_activo(fecha, "FONDOUSD", valorizado=100, tipo="FondoComundeInversion", moneda="dolar_Estadounidense")
    make_activo(fecha, "KO", valorizado=50000, tipo="CEDEARS")
    for moneda, total in (("peso_Argentino", 50000), ("dolar_Estadounidense", 100)):
        make_resumen(
            fecha, moneda=moneda, numero_cuenta=moneda, disponible=0, total=total, total_en_pesos=Decimal("200000")
        )

    scenario = {p.symbol: p.market_value for p in ScenarioAnalysisService()._load_current_positions()}
    risk = {p.simbolo: float(p.valorizado) for p in RiskContributionService()._load_current_invested_positions()}

    assert scenario["FONDOUSD"] == 150000.0
    assert risk["FONDOUSD"] == 150000.0
    assert scenario["KO"] == 50000.0


# --- Estado, macro y veredicto ---


def test_desbalance_compara_porcentajes():
    def state(contribution):
        return _build_decision_portfolio_state({"risk_contribution": {"top_asset": {"contribution_pct": contribution}}})

    assert state(9.47)["key"] == "ok"
    assert state(30)["key"] == "desbalance"


def test_macro_vieja_no_se_usa_para_decidir():
    context = {"riesgo_pais_arg": 950, "riesgo_pais_arg_date": date(2026, 3, 20)}

    assert _build_decision_macro_state(context, today=date(2026, 3, 24))["key"] == "crisis"
    stale = _build_decision_macro_state(context, today=date(2027, 1, 1))
    assert stale["key"] == "desactualizado"
    assert "20/03/2026" in stale["summary"]


def test_una_mejora_del_orden_del_redondeo_no_alcanza():
    verdict = _build_decision_verdict(_proposal(0.01), capital_amount=400000)

    assert verdict["key"] == "no_buy"
    assert "casi no cambia" in verdict["summary"]


def _proposal(score, **delta):
    return {
        "proposal_label": "MCD", "comparison_score": score, "simulation_delta": delta,
        "purchase_plan": [{"symbol": "MCD", "amount": 400000}],
    }


def test_no_comprar_si_la_compra_no_mejora_la_cartera():
    verdict = _build_decision_verdict(
        _proposal(-0.43, expected_return_change=-0.51, fragility_change=0.14, risk_concentration_change=-0.1),
        capital_amount=400000,
    )

    assert verdict["label"] == "No comprar este mes"
    assert verdict["alternative"]["reasons"] == [
        "baja el retorno esperado (-0,51 puntos)", "sube la fragilidad (+0,14 puntos)",
    ]
    assert _build_decision_verdict(_proposal(0), capital_amount=400000)["key"] == "no_buy"
    assert _build_decision_verdict(None, capital_amount=400000)["alternative"] is None


def test_comprar_solo_con_mejora_y_datos_actuales():
    verdict = _build_decision_verdict(_proposal(0.3), capital_amount=407000)
    assert verdict["key"] == "buy"
    assert verdict["leftover"] == 7000
    stale = _build_decision_verdict(_proposal(0.3), capital_amount=400000, macro_state={"key": "desactualizado"})
    assert stale["key"] == "no_buy"
    assert stale["label"] == "No comprar todavía"


# --- Aporte y universo patrimonial ---


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "amount", "warns"),
    [
        (None, 400000, False),
        ("", 400000, False),
        ("650.000", 650000, False),
        ("$ 650.000,50", 650000, False),
        ("100000", 400000, True),
        ("-5", 400000, True),
        ("nan", 400000, True),
        ("9" * 30, 400000, True),
    ],
)
def test_aporte_pedido(raw, amount, warns):
    result = resolve_monthly_contribution({"aporte": raw})

    assert result["amount"] == amount
    assert bool(result["warning"]) is warns


@pytest.mark.django_db
@pytest.mark.parametrize(("valor", "expected"), [("50000", MIN_MONTHLY_CONTRIBUTION), ("700000", 700000), ("x", 400000)])
def test_aporte_configurado_respeta_el_minimo(valor, expected):
    ConfiguracionDashboard.objects.create(clave="contribucion_mensual", valor=valor)

    assert resolve_monthly_contribution()["amount"] == expected


def test_la_caucion_no_se_muestra_dos_veces():
    summary = build_portfolio_scope_summary(
        {"total_iol": 1000, "caucion_colocada": 300, "portafolio_invertido": 700},
        {"cash_immediate_ars": 0, "cash_immediate_usd": 0, "cash_pending_ars": 350, "cash_pending_usd": 0},
    )

    assert summary["cash_settling_sin_caucion"] == 50
    assert summary["invested_pct_total"] == 70.0


@pytest.mark.django_db
def test_planeacion_conserva_el_aporte_elegido(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("u", password="x"))

    content = client.get(reverse("dashboard:planeacion"), {"aporte": "650.000"}).content.decode()
    warned = client.get(reverse("dashboard:planeacion"), {"aporte": "1000"}).content.decode()

    assert 'name="aporte" type="text" inputmode="numeric" autocomplete="off" value="650000"' in content
    assert "El aporte mínimo es de $400.000" in warned


LIQUIDITY_PLAN = {"recommended_blocks": [{"bucket": "liquidity_ars", "label": "Liquidez", "reason": "hoy es el 8,5%"}]}


def test_si_los_objetivos_piden_liquidez_no_hay_compra_que_evaluar():
    verdict = _build_decision_verdict(_proposal(0.69), capital_amount=400000, monthly_plan=LIQUIDITY_PLAN)

    assert verdict["key"] == "liquidity"
    assert verdict["summary"] == "Liquidez: hoy es el 8,5%."
    # Sin candidatos para simular la respuesta es la misma.
    assert _build_decision_verdict(None, capital_amount=400000, monthly_plan=LIQUIDITY_PLAN)["key"] == "liquidity"


def test_un_plan_cargado_a_mano_se_evalua_aunque_falte_liquidez():
    proposal = {**_proposal(0.3), "source_key": "manual_plan"}

    assert _build_decision_verdict(proposal, capital_amount=400000, monthly_plan=LIQUIDITY_PLAN)["key"] == "buy"


def test_si_una_parte_va_a_liquidez_no_se_muestra_como_compra():
    proposal = {
        **_proposal(0.3),
        "purchase_plan": [{"symbol": "CAUCIÓN COLOCADORA", "amount": 300000}, {"symbol": "EEM", "amount": 95000}],
    }

    verdict = _build_decision_verdict(proposal, capital_amount=400000)

    assert [item["symbol"] for item in verdict["purchase_plan"]] == ["EEM"]
    assert (verdict["to_liquidity"], verdict["leftover"]) == (305000, 0)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("verdict", "texto"),
    [
        ({"key": "buy", "purchase_plan": [{"symbol": "EEM", "amount": 300000}]}, "Si hacés esta compra"),
        ({"key": "liquidity"}, "Si dejás todo el aporte en liquidez"),
    ],
)
def test_planeacion_muestra_como_quedan_los_objetivos(
    client, django_user_model, monkeypatch, verdict, texto
):
    for simbolo, pais in (("AAPL", "USA"), ("EEM", "USA")):
        ParametroActivo.objects.create(
            simbolo=simbolo, sector="x", bloque_estrategico="Growth", pais_exposicion=pais, tipo_patrimonial="Equity"
        )
    fecha = timezone.now()
    make_activo(fecha, "AAPL", 300000)
    make_resumen(fecha, disponible=100000)
    filas = {row["key"]: row for row in get_objetivos_tras_aporte(verdict=verdict, aporte=400000)}

    comprado = 300000 if verdict["key"] == "buy" else 0
    assert filas["usa"]["antes"] == 75
    assert filas["usa"]["actual"] == (300000 + comprado) / 800000 * 100
    assert filas["liquidez"]["actual"] == (500000 - comprado) / 800000 * 100

    original = get_planeacion_incremental_context

    def con_veredicto(*args, **kwargs):
        context = original(*args, **kwargs)
        return {**context, "decision_engine_summary": {**context["decision_engine_summary"], "verdict": verdict}}

    monkeypatch.setattr("apps.dashboard.views.get_planeacion_incremental_context", con_veredicto)
    client.force_login(django_user_model.objects.create_user("u", password="x"))
    content = client.get(reverse("dashboard:planeacion")).content.decode()

    assert "Cómo quedan tus objetivos" in content
    assert texto in content
